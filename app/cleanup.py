"""Runs profile clean-ups: a preview in the background, then what a person chose from it. Everything is audited."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any, Literal

import psycopg
from psycopg.types.json import Jsonb

from app import audit, cleanup_sample, logs, sites
from app import cleanup_work as work
from app.cleanup_work import KINDS, Item, Job, Result
from app.connect.smb_clean import SmbCleaner
from app.db import Database
from app.logs import fault
from app.models import Cancelled, RemoteError, SignInRefused, Site, WindowsCredential
from app.routes.deps import Caller
from app.runs import RunConflict, credential
from app.signin import SignIn, SignInBlocked, SignInUnproven
from app.vault import Vault

log = logging.getLogger("citrix_health.cleanup")
PREVIEW_HOURS = 24
KEEP_PREVIEW_DAYS = 30
CANCEL_SECONDS = 30
BATCH = 100
# Seconds to wait before each try to write to the database.
SAVE_WAITS = (0, 2, 5, 10)
FINISH_WAITS = (0, 5, 15, 30)
CUT_OFF = "This was cut off, so part of it may be gone. Look at it"
CUT_OFF_CONTAINER = "This was cut off. Look on the file server whether the container is still attached"
# A sign-in must prove the password on the servers of this job only.
HOST_LISTS = (
    "controllers",
    "cloud_connectors",
    "storefront_servers",
    "pvs_servers",
    "license_server",
    "sampled_hosts",
    "probe_sources",
    "profile_shares",
)
Given = WindowsCredential | Literal["saved"] | None


@dataclass
class Live:
    id: uuid.UUID
    site_id: int
    root: str
    stop: threading.Event = field(default_factory=threading.Event)
    finished: threading.Event = field(default_factory=threading.Event)
    share: Any = None
    progress: str = ""
    job: Job | None = None
    unsaved: list[tuple[int, Item, Result]] = field(default_factory=list)  # results the database did not take

    def tick(self) -> None:
        if self.stop.is_set():
            raise Cancelled

    def check(self) -> None:
        """While a script runs. A container that is being shrunk must not be cut off: it would stay attached."""
        if not (self.job and self.job.hold):
            self.tick()


def place(path: str) -> tuple[str, ...]:
    """The parts of a share's path, with the server's short name, so that two spellings compare equal."""
    host, *rest = path.strip("\\").casefold().split("\\")
    return (host if host.replace(".", "").isdigit() else host.split(".")[0], *rest)


def elsewhere(conn: psycopg.Connection[Any], site: Site, root: str) -> str:
    """The name of another saved site that uses this share, or a folder above or below it."""
    if site.kind == "demo":
        return ""
    own = place(root)
    for row in conn.execute(
        "SELECT name, config FROM sites WHERE id <> %s AND kind <> 'demo' ORDER BY id", (site.id,)
    ):
        for share in row["config"].get("profile_shares") or []:
            if all(a == b for a, b in zip(own, place(share["path"]), strict=False)):
                return row["name"]
    return ""


def shares_of(site: Site) -> list[dict[str, str]]:
    if site.kind == "demo":
        paths = cleanup_sample.demo_profiles.SHARES
        return [{"path": path, "engine": engine} for engine, path in paths.items()]
    return list(site.get("profile_shares"))


def share_of(site: Site, kind: str, root: str) -> dict[str, str]:
    wanted = root.rstrip("\\").casefold()
    for share in shares_of(site):
        if share["path"].rstrip("\\").casefold() == wanted:
            if share["engine"] not in KINDS[kind].engines:
                raise sites.Invalid(
                    f"“{KINDS[kind].title}” does not fit a share of the kind {share['engine']}"
                )
            return share
    raise sites.Invalid("That share is not one of this site's profile shares")


def phrase(kind: str, settings: dict[str, Any], count: int) -> str:
    return f"{work.verb(kind, settings)} {count}"


class Cleaner:
    def __init__(self, db: Database, vault: Vault, sign_in: SignIn) -> None:
        self._db, self._vault, self._sign_in = db, vault, sign_in
        self._live: dict[uuid.UUID, Live] = {}
        # Ends that the database did not take yet, with their site
        self._owed: dict[uuid.UUID, tuple[int, Callable[[], None]]] = {}
        self._lock = threading.Lock()
        self.closing = False
        self.open_share: Callable[[WindowsCredential], Any] = SmbCleaner

    # Starting -----------------------------------------------------------------
    def _enter(self, live: Live) -> None:
        with self._lock:
            if self.closing:
                raise RunConflict("The app is stopping")
            if self._live:  # one at a time, so that two never touch the same files or the same person
                raise RunConflict("A clean-up is already running. Wait for it to finish or cancel it.")
            self._live[live.id] = live

    def _leave(self, live: Live) -> None:
        with self._lock:
            self._live.pop(live.id, None)
        live.finished.set()

    def busy(self, site_id: int) -> bool:
        with self._lock:
            live = [one.site_id for one in self._live.values()]
        # An end that is not saved yet counts too: without its site, what was removed could not be written down.
        return site_id in live or any(owed == site_id for owed, _ in list(self._owed.values()))

    def _write(self, action: Callable[[psycopg.Connection[Any]], None], waits: tuple[float, ...]) -> None:
        """One transaction. A database that is away for a moment must not end a clean-up, so it is tried again."""
        for at, wait in enumerate(waits, 1):
            time.sleep(0 if self.closing else wait)
            try:
                with self._db.connection() as conn:
                    action(conn)
                return
            except (psycopg.OperationalError, psycopg.InterfaceError):
                if at == len(waits) or self.closing:
                    raise

    def _begin(self, live: Live, site: Site, target: Callable[..., None], *args: Any) -> None:
        with logs.about(site, live.id):
            run = logs.carry(target)
        threading.Thread(target=run, args=(live, site, *args), name=f"cleanup-{live.id}", daemon=True).start()

    def _account(self, conn: psycopg.Connection[Any], site: Site, given: Given) -> WindowsCredential | None:
        if site.kind == "demo":
            return None
        account = credential(conn, self._vault, site, "windows", given)
        if account is None:
            raise sites.Invalid("Enter the Windows account that does the clean-up")
        return account

    def preview(
        self, site_id: int, kind: str, root: str, settings: dict[str, Any], given: Given, caller: Caller
    ) -> uuid.UUID:
        with self._db.connection() as conn:
            site = sites.load(conn, site_id)
            root = share_of(site, kind, root)["path"]
            if kind == "orphans" and site.kind != "demo" and not site.get("domain_controller"):
                raise sites.Invalid(
                    "Enter a domain controller in the site's settings first, to look accounts up"
                )
            account = self._account(conn, site, given)
            other = elsewhere(conn, site, root)
        live = Live(uuid.uuid4(), site_id, root)
        self._enter(live)
        try:
            with self._db.connection() as conn:
                _hold_site(conn, site_id)
                conn.execute(
                    "DELETE FROM cleanups WHERE started_at IS NULL AND created_at < now() - make_interval(days => %s)",
                    (KEEP_PREVIEW_DAYS,),
                )
                conn.execute(
                    "INSERT INTO cleanups (id, site_id, kind, root_path, settings, status, sample, client,"
                    " operator, account) VALUES (%s, %s, %s, %s, %s, 'previewing', %s, %s, %s, %s)",
                    (
                        live.id,
                        site_id,
                        kind,
                        root,
                        Jsonb(settings),
                        site.kind == "demo",
                        caller.client,
                        caller.operator,
                        account.username if account else None,
                    ),
                )
            self._begin(live, site, self._preview, kind, settings, other, account, caller)
        except BaseException:
            self._leave(live)
            raise
        return live.id

    def clean(
        self, job_id: uuid.UUID, chosen: list[int], confirm: str, nobody: bool, given: Given, caller: Caller
    ) -> None:
        with self._db.connection() as conn:
            row = self._row(conn, job_id)
            site = sites.load(conn, row["site_id"])
            share_of(site, row["kind"], row["root_path"])
            account = self._account(conn, site, given)
            other = elsewhere(conn, site, row["root_path"])
        live = Live(job_id, site.id, row["root_path"])
        self._enter(live)
        try:
            nobody = nobody and not row["sessions_known"]
            with self._db.connection() as conn:
                _hold_site(conn, site.id)
                items = self._choose(conn, row, chosen, confirm, nobody)
                conn.execute(
                    "UPDATE cleanup_items SET chosen = true WHERE cleanup_id = %s AND n = ANY(%s)",
                    (job_id, chosen),
                )
                audit.record(
                    conn,
                    "cleanup.started",
                    client=caller.client,
                    operator=caller.operator,
                    account=account.username if account else None,
                    site_id=site.id,
                    detail=_about(row)
                    | {
                        "settings": row["settings"],
                        "items": [item.path for _, item in items],
                        "person_said_nobody_is_signed_in": nobody,
                    },
                )
            self._begin(live, site, self._clean, row, items, nobody, other, account, caller)
        except BaseException:
            self._leave(live)
            raise

    def _choose(
        self,
        conn: psycopg.Connection[Any],
        row: dict[str, Any],
        chosen: list[int],
        confirm: str,
        nobody: bool,
    ) -> list[tuple[int, Item]]:
        """Everything the server insists on, whatever the page sent. In one transaction with the start."""
        found = conn.execute(
            "SELECT * FROM cleanup_items WHERE cleanup_id = %s AND n = ANY(%s) ORDER BY n",
            (row["id"], chosen),
        ).fetchall()
        if not chosen or len(found) != len(set(chosen)) or any(r["state"] != "ready" for r in found):
            raise sites.Invalid("Choose items that the preview marked as ready")
        wanted = phrase(row["kind"], row["settings"], len(found))
        if confirm.strip().casefold() != wanted:
            raise sites.Invalid(f"Type “{wanted}” to confirm")
        if not row["sessions_known"] and not nobody and not row["sample"]:
            raise sites.Invalid("The app does not know who is signed in. Confirm that nobody is")
        started = conn.execute(
            "UPDATE cleanups SET status = 'cleaning', started_at = now(), message = NULL WHERE id = %s"
            " AND status = 'ready' AND previewed_at > now() - make_interval(hours => %s) RETURNING id",
            (row["id"], PREVIEW_HOURS),
        ).fetchone()
        if not started:
            raise RunConflict("This preview was already used or is older than a day. Make a new one.")
        return [(r["n"], _item(r)) for r in found]

    def _row(self, conn: psycopg.Connection[Any], job_id: uuid.UUID) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM cleanups WHERE id = %s", (job_id,)).fetchone()
        if not row:
            raise sites.NotFound("That clean-up does not exist")
        return row

    # Working ------------------------------------------------------------------
    def _job(self, live: Live, site: Site, kind: str, settings: dict[str, Any], **more: Any) -> Job:
        def progress(text: str) -> None:
            live.progress = text

        share = share_of(site, kind, live.root)
        live.job = Job(site, live.root, share["engine"], settings, tick=live.tick, progress=progress, **more)
        return live.job

    def _connect(
        self, live: Live, site: Site, kind: str, account: WindowsCredential, caller: Caller
    ) -> dict[str, Any]:
        """Signs in on the server of this job first. A refused password goes no further."""
        live.progress = "Signing in"
        own: dict[str, Any] = {key: "" if key == "license_server" else [] for key in HOST_LISTS}
        if KINDS[kind].on_server:
            own["sampled_hosts"] = [live.root[2:].split("\\")[0]]
        else:
            own["profile_shares"] = [share_of(site, kind, live.root)]
        narrowed = replace(site, config=site.config | own)
        shell = self._sign_in.windows(narrowed, account, caller, live.tick)
        shell.inner.check = live.check
        live.share = self.open_share(account)
        if not KINDS[kind].on_server:
            shell.also(live.root, lambda: live.share.check(live.root))
        return {"shell": shell, "share": live.share}

    def _preview(
        self,
        live: Live,
        site: Site,
        kind: str,
        settings: dict[str, Any],
        other: str,
        account: WindowsCredential | None,
        caller: Caller,
    ) -> None:
        known: bool | None = None
        notes: list[str] = []
        counts = {"ready": 0, "kept": 0, "unknown": 0}

        def read() -> None:
            nonlocal known, notes
            job: Job | None = None
            if account is None:
                known, found = True, cleanup_sample.items(site, kind, settings)
            else:
                parts = self._connect(live, site, kind, account, caller)
                job = self._job(live, site, kind, settings, elsewhere=other, **parts)
                live.progress = "Reading who is signed in"
                job.sessions.read()
                found = KINDS[kind].preview(job)
            batch: list[tuple[int, Item]] = []
            n = 0
            for item in found:
                live.tick()
                n += 1
                counts[item.state] += 1
                batch.append((n, item))
                live.progress = f"{n} looked at"
                if len(batch) >= BATCH:
                    self._save(live.id, batch)
                    batch = []
            self._save(live.id, batch)
            if job:  # asked at the end, because the folders can show that the names say nothing
                known, notes = job.sessions.known, job.notes
                if not known:
                    notes.append(f"It is not known who is signed in. {job.sessions.why}")

        status, message = self._guarded(live, read)
        status = "ready" if status == "done" else status
        detail = {"kind": kind, "share": live.root, "settings": settings, "found": counts}
        self._finish(live, site, "cleanup.previewed", status, message, account, caller, detail, known, notes)

    def _save(self, job_id: uuid.UUID, batch: list[tuple[int, Item]]) -> None:
        if not batch:
            return
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO cleanup_items (cleanup_id, n, path, username, state, reason, bytes, files, last_write)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [
                    (job_id, n, i.path, i.user, i.state, i.reason, i.bytes, i.files, i.last_write)
                    for n, i in batch
                ],
            )

    def _clean(
        self,
        live: Live,
        site: Site,
        row: dict[str, Any],
        items: list[tuple[int, Item]],
        nobody: bool,
        other: str,
        account: WindowsCredential | None,
        caller: Caller,
    ) -> None:
        kind, settings = row["kind"], row["settings"]
        counts: dict[str, int] = {}
        freed = 0

        def do() -> None:
            nonlocal freed
            handle: Callable[[Item], Result]
            if account is None:

                def handle(item: Item) -> Result:
                    return cleanup_sample.result(kind, settings, item)
            else:
                parts = self._connect(live, site, kind, account, caller)
                more = {"nobody_signed_in": nobody, "elsewhere": other}
                job = self._job(live, site, kind, settings, **more, **parts)
                if not KINDS[kind].on_server:  # a container in use is locked, whatever its folder is called
                    job.folders = self._folders(live.id)

                def handle(item: Item) -> Result:
                    job.removed, job.aside, job.moving = None, "", ""
                    return KINDS[kind].clean(job, item)

            for at, (n, item) in enumerate(items, 1):
                live.tick()
                live.progress = f"{at} of {len(items)}"
                self._mark(live.id, n)
                stopped: BaseException | None = None
                try:
                    result = handle(item)
                except RemoteError as err:
                    result = _halted(live.job, err)
                    stopped = err if work.lost(err) else None
                except BaseException as err:  # noqa: BLE001 - what happened to this item is saved first
                    result, stopped = _halted(live.job, err), err
                counts[result.outcome] = counts.get(result.outcome, 0) + 1
                freed += result.freed
                self._save_result(live, site, n, item, result, account, caller)
                if stopped:
                    raise stopped

        status, message = self._guarded(live, do)
        detail = _about(row) | {"chosen": len(items), "results": counts, "freed_bytes": freed}
        self._finish(live, site, "cleanup.finished", status, message, account, caller, detail)

    def _folders(self, job_id: uuid.UUID) -> list[work.Names]:
        with self._db.connection() as conn:
            rows = conn.execute("SELECT path FROM cleanup_items WHERE cleanup_id = %s", (job_id,)).fetchall()
        return [work.names_of(row["path"]) for row in rows]

    def _mark(self, job_id: uuid.UUID, n: int) -> None:
        """Before anything is removed, the database must know about it."""

        def write(conn: psycopg.Connection[Any]) -> None:
            if not conn.execute(
                "UPDATE cleanup_items SET result = 'working' WHERE cleanup_id = %s AND n = %s", (job_id, n)
            ).rowcount:
                raise sites.Invalid("This clean-up is not in the database any more, so it stopped")

        self._write(write, SAVE_WAITS)

    def _save_result(
        self,
        live: Live,
        site: Site,
        n: int,
        item: Item,
        result: Result,
        account: WindowsCredential | None,
        caller: Caller,
    ) -> None:
        try:
            self._write(
                lambda conn: self._put_result(conn, live, site, n, item, result, account, caller), SAVE_WAITS
            )
        except (psycopg.OperationalError, psycopg.InterfaceError):
            live.unsaved.append((n, item, result))
            raise

    def _put_result(
        self,
        conn: psycopg.Connection[Any],
        live: Live,
        site: Site,
        n: int,
        item: Item,
        result: Result,
        account: WindowsCredential | None,
        caller: Caller,
    ) -> None:
        saved = conn.execute(
            "UPDATE cleanup_items SET result = %s, result_text = %s, freed = %s, done_at = now()"
            " WHERE cleanup_id = %s AND n = %s AND result = 'working'",
            (result.outcome, result.text, result.freed, live.id, n),
        ).rowcount
        if not saved:  # an earlier try got through, and only its answer was lost
            return
        audit.record(
            conn,
            "cleanup.item",
            client=caller.client,
            operator=caller.operator,
            account=account.username if account else None,
            site_id=site.id,
            detail={
                "cleanup_id": str(live.id),
                "share": live.root,
                "path": item.path,
                "result": result.outcome,
                "text": result.text,
                "freed_bytes": result.freed,
            },
        )

    # Ending -------------------------------------------------------------------
    def _guarded(self, live: Live, body: Callable[[], None]) -> tuple[str, str | None]:
        """Runs the work. Whatever happens, there is a status and a reason to show."""
        try:
            body()
            return "done", None
        except Cancelled:
            return ("interrupted", "The app stopped") if self.closing else ("cancelled", "Cancelled")
        except (SignInRefused, SignInBlocked, SignInUnproven, sites.Invalid) as err:
            return "failed", str(err)
        except RemoteError as err:
            if live.stop.is_set() and not isinstance(
                err, work.Stopped
            ):  # closing the connection is how a cancel gets through to a slow server
                return ("interrupted", "The app stopped") if self.closing else ("cancelled", "Cancelled")
            return "failed", str(err)
        except (psycopg.OperationalError, psycopg.InterfaceError) as err:
            log.error("Clean-up lost the database: %s", fault(err))
            return "failed", "The database was not available, so the clean-up stopped"
        except Exception as err:  # noqa: BLE001 - it must always end with a status
            log.error("Clean-up failed: %s", fault(err))
            return "failed", f"The clean-up stopped because of a fault in the app ({type(err).__name__})"

    def _finish(
        self,
        live: Live,
        site: Site,
        event: str,
        status: str,
        message: str | None,
        account: WindowsCredential | None,
        caller: Caller,
        detail: dict[str, Any],
        known: bool | None = None,
        notes: list[str] | None = None,
    ) -> None:
        def write(conn: psycopg.Connection[Any]) -> None:
            for n, item, result in live.unsaved:
                self._put_result(conn, live, site, n, item, result, account, caller)
            ended = conn.execute(
                "UPDATE cleanups SET status = %s, message = %s,"
                " previewed_at = CASE WHEN %s = 'ready' THEN now() ELSE previewed_at END,"
                " finished_at = CASE WHEN %s = 'ready' THEN NULL ELSE now() END,"
                " sessions_known = coalesce(%s, sessions_known), notes = coalesce(%s, notes)"
                " WHERE id = %s AND status IN ('previewing', 'cleaning') RETURNING *",
                (
                    status,
                    message,
                    status,
                    status,
                    known,
                    Jsonb(notes) if notes is not None else None,
                    live.id,
                ),
            ).fetchone()
            if not ended:  # an earlier try got through, and only its answer was lost
                return
            _close_items(conn, ended, client=caller.client, operator=caller.operator)
            audit.record(
                conn,
                event,
                client=caller.client,
                operator=caller.operator,
                account=account.username if account else None,
                site_id=site.id,
                detail={"cleanup_id": str(live.id), "status": status, "message": message} | detail,
            )

        try:
            if live.share is not None:
                try:
                    live.share.close()
                except Exception as err:  # noqa: BLE001 - the result matters more than a tidy goodbye
                    log.warning("The connection to the share did not close: %s", fault(err))
            try:
                self._write(write, FINISH_WAITS)
            except (psycopg.OperationalError, psycopg.InterfaceError):
                self._owed[live.id] = (live.site_id, lambda: self._write(write, (0,)))
                raise
            logs.note(
                log, logging.INFO, f"{event.replace('.', ' ').capitalize()}: {status}", kind=detail["kind"]
            )
        except Exception as err:  # noqa: BLE001 - `recover` puts it right later
            log.error("The end of a clean-up could not be saved: %s", fault(err))
        finally:
            self._leave(live)

    def progress(self, job_id: uuid.UUID) -> str | None:
        live = self._live.get(job_id)
        return live.progress if live else None

    def stopping(self, job_id: uuid.UUID) -> bool:
        live = self._live.get(job_id)
        return bool(live and live.stop.is_set())

    def cancel(self, job_id: uuid.UUID, caller: Caller) -> bool:
        live = self._live.get(job_id)
        if live is None or live.stop.is_set():
            return False
        with self._db.connection() as conn:
            audit.record(
                conn,
                "cleanup.cancelled",
                client=caller.client,
                operator=caller.operator,
                site_id=live.site_id,
                detail={"cleanup_id": str(job_id), "share": live.root},
            )
        live.stop.set()

        def close() -> None:
            if not live.finished.is_set() and live.share is not None:
                live.share.close()

        timer = threading.Timer(CANCEL_SECONDS, close)
        timer.daemon = True
        timer.start()
        return True

    def recover(self, restart: bool = False) -> int:
        """Ends what the database shows as active although nothing here is doing it. Also saves owed ends."""
        for job_id, (_, write) in list(self._owed.items()):
            write()
            del self._owed[job_id]
        message = "The app stopped" if restart else "The clean-up was cut off"
        count = 0
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT id FROM cleanups WHERE status IN ('previewing', 'cleaning')"
            ).fetchall()
            # Looked at after the reading: what is missing here has ended, or never was here.
            for job_id in [r["id"] for r in rows if r["id"] not in self._live and r["id"] not in self._owed]:
                row = conn.execute(
                    "UPDATE cleanups SET status = 'interrupted', finished_at = now(), message = %s"
                    " WHERE id = %s AND status IN ('previewing', 'cleaning') RETURNING *",
                    (message, job_id),
                ).fetchone()
                if not row:
                    continue
                count += 1
                _close_items(conn, row, client="app")
                found = conn.execute(
                    "SELECT result, count(*) AS n, coalesce(sum(freed), 0)::bigint AS freed FROM cleanup_items"
                    " WHERE cleanup_id = %s AND result IS NOT NULL GROUP BY result",
                    (job_id,),
                ).fetchall()
                audit.record(
                    conn,
                    "cleanup.finished" if row["started_at"] else "cleanup.previewed",
                    client="app",
                    site_id=row["site_id"],
                    detail=_about(row)
                    | {
                        "status": "interrupted",
                        "message": message,
                        "results": {r["result"]: r["n"] for r in found},
                        "freed_bytes": sum(r["freed"] for r in found),
                    },
                )
        return count

    def close(self, seconds: float = 5) -> None:
        with self._lock:
            self.closing = True
            active = list(self._live.values())
        for live in active:
            live.stop.set()
        deadline = time.monotonic() + seconds
        for live in active:
            live.finished.wait(max(0.0, deadline - time.monotonic()))


def _hold_site(conn: psycopg.Connection[Any], site_id: int) -> None:
    """Until this transaction ends, the site cannot be deleted. After that it can see that work is going on."""
    if not conn.execute("SELECT 1 FROM sites WHERE id = %s FOR SHARE", (site_id,)).fetchone():
        raise sites.NotFound("That site does not exist")


def _close_items(conn: psycopg.Connection[Any], row: dict[str, Any], **who: Any) -> None:
    """Items that were in hand when the work was cut off. Each gets a result and a line in the audit trail."""
    text = CUT_OFF_CONTAINER if row["kind"] == "containers" else CUT_OFF
    for item in conn.execute(
        "UPDATE cleanup_items SET result = 'failed', result_text = %s, done_at = now()"
        " WHERE cleanup_id = %s AND result = 'working' RETURNING path",
        (text, row["id"]),
    ).fetchall():
        audit.record(
            conn,
            "cleanup.item",
            site_id=row["site_id"],
            detail=_about(row) | {"path": item["path"], "result": "failed", "text": text},
            **who,
        )


def _halted(job: Job | None, err: BaseException) -> Result:
    """What became of the item in hand when something ended it early."""
    if isinstance(err, Cancelled):
        why = "Cancelled"
    elif isinstance(err, (RemoteError, SignInRefused, SignInBlocked, SignInUnproven)):
        why = str(err).rstrip(".")
    else:
        why = f"Stopped by a fault in the app ({type(err).__name__})"
    gone, aside = (job.removed, job.aside) if job else (None, "")
    if aside or (gone and gone.files):
        files, size = (gone.files, gone.bytes) if gone else (0, 0)
        rest = f". The rest is in {aside}" if aside else ""
        return Result("partly", f"{why}. {files} files were removed before that{rest}", size)
    if job and job.moving:
        return Result("failed", f"{why}. It may have been moved to {job.moving}. Look there")
    if isinstance(err, Cancelled):
        return Result("skipped", "Cancelled before anything was removed")
    return Result("failed", why)


def _about(row: dict[str, Any]) -> dict[str, Any]:
    return {"cleanup_id": str(row["id"]), "kind": row["kind"], "share": row["root_path"]}


def _item(row: dict[str, Any]) -> Item:
    return Item(
        row["path"],
        row["username"],
        row["state"],
        row["reason"],
        row["bytes"],
        row["files"],
        row["last_write"],
    )
