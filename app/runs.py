"""The run engine: one run per site at a time, each in its own thread, results saved as they arrive."""

from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

import psycopg
from psycopg.types.json import Jsonb

from app import audit, catalog, logs, sites
from app.connect.winrm import WinRm
from app.context import Context, RemotePowerShell
from app.db import Database, clean, upsert
from app.logs import fault
from app.models import (
    Cancelled,
    Check,
    CloudCredential,
    Observation,
    Pack,
    RecordKind,
    RemoteError,
    SignInRefused,
    Site,
    WindowsCredential,
)
from app.routes.deps import Caller
from app.settings import Settings
from app.signin import (
    Connect,
    GuardedPowerShell,
    NoWindowsAccount,
    SignIn,
    SignInBlocked,
    SignInUnproven,
    account_name,
)
from app.vault import Vault

log = logging.getLogger("citrix_health.runs")
check_log = logging.getLogger("citrix_health.checks")
# Results named after a person or a person's profile folder.
ABOUT_PERSONS = {f"PRO-{n:02}" for n in range(1, 13) if n != 2} | {"LOG-11", "FAIL-04", "FAIL-05"}
NAMES_IN_REASON = {"PRO-08", "PRO-12"}
SAVED: Literal["saved"] = "saved"
PACK_SECONDS = 15 * 60
PROFILE_IDLE_SECONDS = 30 * 60
BATCH = 200
BATCH_SECONDS = 2.0
NOT_REPORTED = "The check did not report a value"
NEEDS_WINDOWS = "Needs a Windows account, and none was given for this run"


class RunConflict(Exception):
    """The site already has a run."""


@dataclass(frozen=True)
class RunRequest:
    site_id: int
    packs: tuple[str, ...]
    windows: WindowsCredential | Literal["saved"] | None
    cloud: CloudCredential | Literal["saved"] | None
    caller: Caller
    trigger: Literal["manual", "schedule"] = "manual"


class StopSignal(threading.Event):
    """Set when the person cancels. Also reads as set when the present pack has used up its time."""

    def __init__(self) -> None:
        super().__init__()
        self._seconds: float | None = None
        self._from_last_result = False
        self._start = time.monotonic()

    def start_clock(self, seconds: float | None, from_last_result: bool = False) -> None:
        self._seconds, self._from_last_result, self._start = seconds, from_last_result, time.monotonic()

    def touch(self) -> None:
        if self._from_last_result:
            self._start = time.monotonic()

    @property
    def cancelled(self) -> bool:
        return super().is_set()

    @property
    def out_of_time(self) -> bool:
        return self._seconds is not None and time.monotonic() - self._start > self._seconds

    def is_set(self) -> bool:
        return self.cancelled or self.out_of_time


@dataclass
class LiveRun:
    """What the page can follow while the run is active."""

    id: uuid.UUID
    site: Site
    stop: StopSignal = field(default_factory=StopSignal)
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    finished: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None

    def publish(self, name: str, data: dict[str, Any]) -> None:
        self.events.append((name, data))


def is_excluded(entity: str, patterns: Iterable[str]) -> bool:
    """`Test*` matches `Test-VDI`, `test-vdi.corp.example`, `CORP\\Test-VDI` and `Test-VDI|D:`."""
    names = [entity]
    for part in entity.split("|"):
        short = part.rsplit("\\", 1)[-1]
        names += [part, short, short.split(".", 1)[0]]
    for pattern in patterns:
        text = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern.strip())
        if text and any(re.fullmatch(text, name, re.IGNORECASE | re.DOTALL) for name in names):
            return True
    return False


def needs(site: Site, packs: Iterable[Pack]) -> tuple[bool, bool]:
    """(a Windows account is required, a Citrix Cloud client is required)"""
    packs = list(packs)
    if site.kind == "demo":
        return False, False
    if site.kind == "cloud":
        cloud = any(p.collect_cloud for p in packs)
        return not cloud and any(p.needs_windows for p in packs), cloud
    return any(p.needs_windows for p in packs), False


def credential(
    conn: psycopg.Connection[Any],
    vault: Vault,
    site: Site,
    kind: Literal["windows", "cloud"],
    given: WindowsCredential | CloudCredential | Literal["saved"] | None,
) -> Any:
    return sites.load_account(conn, vault, site, kind) if given == SAVED else given


def _log_unknown(pack: str, check: Check, entity: str, text: str) -> None:
    """Why a value is not known. A result about a person is logged without the name."""
    person = check.id in ABOUT_PERSONS
    parts = entity.split("|")
    entity = parts[0] if len(parts) > 2 else entity  # the machine, without the user of the session
    reason = "The reason is with the result" if check.id in NAMES_IN_REASON else text
    logs.note(
        check_log,
        logging.INFO,
        f"Not known: {check.title}" + ("" if person else f", {entity}") + f". {reason}",
        check=check.id,
        pack=pack,
        about=None if person else entity,
    )


def _counted(counts: Counter[str]) -> str:
    return ", ".join(f"{n:,} {status.replace('_', ' ')}" for status, n in sorted(counts.items())) or "none"


class RunSink:
    """Judges observations, applies exclusions and writes in batches. Used by several threads."""

    def __init__(
        self,
        db: Database,
        live: LiveRun,
        packs: Iterable[Pack],
        hash_key: bytes,
    ) -> None:
        self._db = db
        self._live = live
        self._site = live.site
        self._hash_key = hash_key
        self._exclusions = live.site.get("exclusions")
        self._pack_of = {c.id: (p.id, c) for p in packs for c in catalog.checks_for(p, live.site)}
        self._lock = threading.RLock()
        self._results: list[dict[str, Any]] = []
        self._records: dict[str, list[dict[str, Any]]] = {}
        self._status: dict[tuple[str, str], str] = {}
        self._reported: set[str] = set()
        self._excluded: set[tuple[str, str]] = set()
        self._ignored: set[str] = set()
        self._last_write = time.monotonic()
        self.new_rows: dict[str, int] = {}
        self.record_problems: set[str] = set()

    # Sink protocol ----------------------------------------------------------
    def observation(self, obs: Observation) -> None:
        self._live.stop.touch()
        known = self._pack_of.get(obs.check)
        if known is None:
            if obs.check not in self._ignored:
                self._ignored.add(obs.check)
                log.debug("Ignored check %s: it does not apply to this site or pack", obs.check)
            return
        pack, check = known
        entity = clean(obs.entity) or self._site.name
        value = clean(obs.value)
        verdict = catalog.evaluate(
            Observation(obs.check, entity, obs.read, value, obs.reason), self._site.thresholds
        )
        key = (obs.check, entity)
        with self._lock:
            self._reported.add(obs.check)
            if is_excluded(entity, self._exclusions):
                self._excluded.add(key)
                return
            if key in self._status:
                self._repeated(pack, check, key)
                return
            self._status[key] = verdict.status
            row = {
                "run_id": self._live.id,
                "pack": pack,
                "check_id": obs.check,
                "entity": entity,
                "value": None if value is None else Jsonb(value),
                "status": verdict.status,
                "text": clean(verdict.text)[:2000],
            }
            self._results.append(row)
            self._tell(pack, check, entity, verdict.status, row["text"])
            if verdict.status == "unknown":
                _log_unknown(pack, check, entity, row["text"])
            self._write_if_due()

    def record(self, kind: RecordKind, data: dict[str, Any]) -> None:
        self._live.stop.touch()
        with self._lock:
            self._records.setdefault(kind, []).append(data)
            self._write_if_due()

    def progress(self, text: str) -> None:
        self._live.stop.touch()
        self._live.publish("progress", {"text": str(clean(text))[:500]})
        log.debug("%s", text)
        with self._lock:
            self._write_if_due()

    # Totals -----------------------------------------------------------------
    @property
    def excluded_count(self) -> int:
        return len(self._excluded)

    def count(self, status: str) -> int:
        with self._lock:
            return sum(1 for s in self._status.values() if s == status)

    def counts(self) -> Counter[str]:
        with self._lock:
            return Counter(self._status.values())

    def fill(self, pack: Pack, reason: str, read: Literal["failed", "not_applicable"] = "failed") -> None:
        """Every check of the pack that said nothing is shown with the reason, never left out."""
        for check in catalog.checks_for(pack, self._site):
            if check.id not in self._reported:
                self.observation(Observation(check.id, self._site.name, read, None, reason))

    # Writing ----------------------------------------------------------------
    def _tell(self, pack: str, check: Check, entity: str, status: str, text: str) -> None:
        self._live.publish(
            "result",
            {
                "pack": pack,
                "check_id": check.id,
                "title": check.title,
                "entity": entity,
                "status": status,
                "text": text,
            },
        )

    def _repeated(self, pack: str, check: Check, key: tuple[str, str]) -> None:
        """The first value stays, but two answers for one thing cannot be trusted."""
        if self._status[key] == "unknown":
            return
        self._status[key] = "unknown"
        self.flush()
        with self._db.connection() as conn:
            row = conn.execute(
                "UPDATE results SET status = 'unknown', text = 'Reported more than once. First: ' || text"
                " WHERE run_id = %s AND check_id = %s AND entity = %s RETURNING text",
                (self._live.id, *key),
            ).fetchone()
        self._tell(pack, check, key[1], "unknown", row["text"] if row else "Reported more than once")

    def _write_if_due(self) -> None:
        waiting = len(self._results) + sum(map(len, self._records.values()))
        if waiting >= BATCH or (waiting and time.monotonic() - self._last_write > BATCH_SECONDS):
            self.flush()

    def flush(self) -> None:
        with self._lock:
            results, self._results = self._results, []
            records, self._records = self._records, {}
            self._last_write = time.monotonic()
            if results:
                with self._db.connection() as conn, conn.cursor() as cur:
                    cur.executemany(
                        "INSERT INTO results (run_id, pack, check_id, entity, value, status, text) VALUES"
                        " (%(run_id)s, %(pack)s, %(check_id)s, %(entity)s, %(value)s, %(status)s, %(text)s)",
                        results,
                    )
            for kind, rows in records.items():
                self._save_records(kind, rows)

    def _save_records(self, kind: str, rows: list[dict[str, Any]]) -> None:
        from app import trends

        try:
            with self._db.connection() as conn:
                if kind == "profile":
                    own = {"run_id": self._live.id, "site_id": self._site.id}
                    new = upsert(conn, "profiles", [r | own for r in rows], ("run_id", "root_path", "folder"))
                else:
                    new = trends.store(conn, self._site, kind, rows, self._hash_key)  # type: ignore[arg-type]
            self.new_rows[kind] = self.new_rows.get(kind, 0) + new
        except (psycopg.OperationalError, psycopg.InterfaceError):
            raise
        except (psycopg.Error, ValueError, KeyError, TypeError, AttributeError) as err:
            log.error("Could not save %s records: %s", kind, fault(err))
            self.record_problems.add(kind)


class RunEngine:
    def __init__(self, db: Database, settings: Settings, vault: Vault, connect: Connect = WinRm) -> None:
        self._db = db
        self._settings = settings
        self._vault = vault
        self.sign_in = SignIn(db, vault, connect)
        self._live: dict[uuid.UUID, LiveRun] = {}
        self._busy: set[int] = set()
        self._lock = threading.Lock()
        self.closing = False

    # Looking ----------------------------------------------------------------
    def live(self, run_id: uuid.UUID) -> LiveRun | None:
        return self._live.get(run_id)

    def busy(self, site_id: int) -> bool:
        return site_id in self._busy

    def recover(self) -> int:
        """Runs the database shows as active but nothing here is running were cut off by a restart."""
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT id, site_id FROM runs WHERE status IN ('queued', 'running')"
            ).fetchall()
            lost = [r for r in rows if r["id"] not in self._live]
            for row in lost:
                conn.execute(
                    "UPDATE runs SET status = 'interrupted', finished_at = now(),"
                    " message = 'The app stopped during this run' WHERE id = %s",
                    (row["id"],),
                )
                audit.record(
                    conn,
                    "run.finished",
                    client="app",
                    site_id=row["site_id"],
                    detail={"run_id": str(row["id"]), "status": "interrupted"},
                )
                with logs.about(run_id=row["id"]):
                    log.warning("The app stopped during this run, so it is marked as interrupted")
        return len(lost)

    # Starting ---------------------------------------------------------------
    def start(self, request: RunRequest, after: Callable[[uuid.UUID, str], None] | None = None) -> uuid.UUID:
        with self._lock:
            if self.closing:
                raise RunConflict("The app is stopping")
            if request.site_id in self._busy:
                raise RunConflict("This site already has a run. Wait for it to finish or cancel it.")
            self._busy.add(request.site_id)
        try:
            live, packs, windows, cloud = self._prepare(request)
        except BaseException:
            self._busy.discard(request.site_id)
            raise
        args = (live, packs, windows, cloud, request.caller, after)
        with logs.about(live.site, live.id):
            logs.note(
                log,
                logging.INFO,
                "Run queued",
                packs=[p.id for p in packs],
                started_by=request.trigger,
                accounts=[account_name(c) for c in (windows, cloud) if c] or None,
            )
            work = logs.carry(self._run)
        live.thread = threading.Thread(target=work, args=args, name=f"run-{live.id}", daemon=True)
        live.thread.start()
        return live.id

    def _prepare(self, request: RunRequest) -> tuple[LiveRun, list[Pack], Any, Any]:
        with self._db.connection() as conn:
            site = sites.load(conn, request.site_id)
            packs = choose_packs(site, request.packs)
            need_windows, need_cloud = needs(site, packs)
            demo = site.kind == "demo"
            windows = None if demo else credential(conn, self._vault, site, "windows", request.windows)
            cloud = (
                credential(conn, self._vault, site, "cloud", request.cloud) if site.kind == "cloud" else None
            )
        if need_windows and windows is None:
            raise sites.Invalid("Enter a Windows account for these checks")
        if need_cloud and cloud is None:
            raise sites.Invalid("Enter the Citrix Cloud client ID and secret for these checks")
        if site.kind == "onprem" and windows and not sites.sign_in_targets(site):
            raise sites.Invalid("Add at least one server or profile share to this site first")
        used = [c for c in (windows, cloud) if c]
        for one in used:
            self.sign_in.check_limit(one, request.caller, site.id)
        live = LiveRun(uuid.uuid4(), site)
        how = {
            "windows": _how(request.windows, windows),
            "cloud": _how(request.cloud, cloud),
        }
        self._live[live.id] = live
        try:
            with self._db.connection() as conn:
                self._insert(conn, live, packs, request, " and ".join(map(account_name, used)) or None, how)
        except BaseException:
            self._live.pop(live.id, None)
            raise
        return live, packs, windows, cloud

    @staticmethod
    def _insert(
        conn: psycopg.Connection[Any],
        live: LiveRun,
        packs: list[Pack],
        request: RunRequest,
        account: str | None,
        how: dict[str, str],
    ) -> None:
        site, ids = live.site, [p.id for p in packs]
        limits: dict[str, Any] = {}
        for pack in packs:
            for check in catalog.checks_for(pack, site):
                limits |= {n: site.thresholds.get(n, v) for n, v in check.thresholds.items()}
        conn.execute(
            "INSERT INTO runs (id, site_id, site_name, site_kind, packs, trigger, account, operator, client,"
            " status, thresholds, exclusions)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'running', %s, %s)",
            (
                live.id,
                site.id,
                site.name,
                site.kind,
                ids,
                request.trigger,
                account,
                request.caller.operator,
                request.caller.client,
                Jsonb(clean(limits)),
                site.get("exclusions"),
            ),
        )
        audit.record(
            conn,
            "run.started",
            client=request.caller.client,
            operator=request.caller.operator,
            account=account,
            site_id=site.id,
            detail={
                "run_id": str(live.id),
                "site": site.name,
                "packs": ids,
                "trigger": request.trigger,
                "account_source": how,
                "targets": [target for _, target in sites.sign_in_targets(site)],
            },
        )

    # Running ----------------------------------------------------------------
    def _run(
        self,
        live: LiveRun,
        packs: list[Pack],
        windows: WindowsCredential | None,
        cloud: CloudCredential | None,
        caller: Caller,
        after: Callable[[uuid.UUID, str], None] | None,
    ) -> None:
        sink = RunSink(self._db, live, packs, self._settings.hash_key)
        status, message, start = "failed", None, time.perf_counter()
        logs.note(log, logging.INFO, "Run started")
        try:
            self._collect(live, sink, packs, windows, cloud, caller)
            sink.flush()
            status = "done_with_unknowns" if sink.count("unknown") else "done"
            if sink.record_problems:
                status = "done_with_unknowns"
                message = "Some records could not be saved: " + ", ".join(sorted(sink.record_problems))
        except Cancelled:
            status = "interrupted" if self.closing else "cancelled"
            message = "The app stopped during this run" if self.closing else "Cancelled"
        except (SignInRefused, SignInBlocked, SignInUnproven) as err:
            message = str(err)
        except (psycopg.OperationalError, psycopg.InterfaceError) as err:
            log.error("Run %s lost the database: %s", live.id, fault(err))
            message = "The database was not available, so the run stopped"
        except Exception as err:  # noqa: BLE001 - a run must always end with a status
            log.error("Run %s failed: %s", live.id, fault(err))
            message = f"The run stopped because of a fault in the app ({type(err).__name__})"
        finally:
            level = logging.INFO if status in ("done", "done_with_unknowns", "cancelled") else logging.WARNING
            logs.note(
                log,
                level,
                f"Run finished: {status.replace('_', ' ')}" + (f". {message}" if message else ""),
                logs.since(start),
                results=_counted(sink.counts()),
                excluded=sink.excluded_count,
            )
            self._finish(live, sink, status, message, caller)
        if after and not self.closing:
            try:
                after(live.id, status)
            except Exception as err:  # noqa: BLE001 - the run itself is already saved
                log.error("Work after run %s failed: %s", live.id, fault(err))

    def _collect(
        self,
        live: LiveRun,
        sink: RunSink,
        packs: list[Pack],
        windows: WindowsCredential | None,
        cloud: CloudCredential | None,
        caller: Caller,
    ) -> None:
        site = live.site
        ps: RemotePowerShell = NoWindowsAccount()

        def check() -> None:
            if live.stop.is_set():
                raise Cancelled

        if windows:
            live.publish("progress", {"text": "Checking the Windows account on one server"})
            ps = self.sign_in.windows(site, windows, caller, check)
        if cloud:
            live.publish("progress", {"text": "Signing in to Citrix Cloud"})
            self.sign_in.cloud(site, cloud, caller, check)
        ctx = Context(site, sink, ps, windows, cloud, live.stop)
        if any(pack.id == "profiles" for pack in packs):
            from app.packs.profiles import previous_sizes

            with self._db.connection() as conn:
                ctx.previous_profiles = previous_sizes(conn, site.id, datetime.now(UTC))
        for number, pack in enumerate(packs, 1):
            live.stop.start_clock(None)
            ctx.check_cancelled()
            live.publish("progress", {"text": f"{pack.title} ({number} of {len(packs)})", "pack": pack.id})
            self._logged_pack(live, sink, ctx, pack)
            if isinstance(ps, GuardedPowerShell) and ps.refused:
                raise SignInRefused(
                    "The account was refused during the run. The remaining checks were not run."
                )

    def _logged_pack(self, live: LiveRun, sink: RunSink, ctx: Context, pack: Pack) -> None:
        before = sink.counts()
        logs.note(log, logging.INFO, f"Pack started: {pack.title}", pack=pack.id)
        with logs.timed(log, f"Pack finished: {pack.title}", logging.INFO, pack=pack.id) as found:
            try:
                self._collect_pack(live, sink, ctx, pack)
            finally:
                found["results"] = _counted(sink.counts() - before)

    def _collect_pack(self, live: LiveRun, sink: RunSink, ctx: Context, pack: Pack) -> None:
        profiles = pack.id == "profiles"
        live.stop.start_clock(PROFILE_IDLE_SECONDS if profiles else PACK_SECONDS, from_last_result=profiles)
        reason = NOT_REPORTED
        try:
            if live.site.kind == "demo":
                from app import demo

                demo.collect(ctx, pack)
            elif live.site.kind == "cloud" and pack.collect_cloud:
                pack.collect_cloud(ctx)
            elif pack.needs_windows and ctx.windows is None:
                sink.fill(pack, NEEDS_WINDOWS, "not_applicable")
            else:
                pack.collect(ctx)
        except Cancelled:
            if live.stop.cancelled:
                sink.flush()
                raise
            reason = "The check was stopped because it took too long"
        except SignInRefused:
            sink.flush()
            raise
        except RemoteError as err:
            reason = str(err)
        except (psycopg.OperationalError, psycopg.InterfaceError):
            raise
        except Exception as err:  # noqa: BLE001 - one faulty pack must not stop the others
            log.error("Pack %s failed: %s", pack.id, fault(err))
            reason = f"The check stopped because of a fault in the app ({type(err).__name__})"
        live.stop.start_clock(None)
        sink.fill(pack, reason)
        sink.flush()

    def _finish(self, live: LiveRun, sink: RunSink, status: str, message: str | None, caller: Caller) -> None:
        for wait in (0, 1, 3, 10):
            time.sleep(wait)
            try:
                with self._db.connection() as conn:
                    conn.execute(
                        "UPDATE runs SET status = %s, message = %s, finished_at = now(), excluded_count = %s"
                        " WHERE id = %s",
                        (status, message, sink.excluded_count, live.id),
                    )
                    audit.record(
                        conn,
                        "run.finished",
                        client=caller.client,
                        operator=caller.operator,
                        site_id=live.site.id,
                        detail={"run_id": str(live.id), "status": status, "message": message},
                    )
                break
            except psycopg.Error as err:
                log.error("Could not save the end of run %s: %s", live.id, fault(err))
        # If every try failed, recover() marks the run interrupted once the database is back.
        self._live.pop(live.id, None)
        self._busy.discard(live.site.id)
        live.publish("finished", {"status": status, "message": message})
        live.finished.set()

    # Stopping ---------------------------------------------------------------
    def cancel(self, run_id: uuid.UUID) -> bool:
        live = self._live.get(run_id)
        if live is None:
            return False
        live.stop.set()
        with logs.about(live.site, live.id):
            log.info("Cancel asked for")
        return True

    def close(self, seconds: float = 10) -> None:
        with self._lock:
            self.closing = True
        active = list(self._live.values())
        for live in active:
            live.stop.set()
        deadline = time.monotonic() + seconds
        for live in active:
            live.finished.wait(max(0.0, deadline - time.monotonic()))


def _how(given: Any, found: Any) -> str:
    if found is None:
        return "none"
    return "saved" if given == SAVED else "typed"


def choose_packs(site: Site, ids: Iterable[str]) -> list[Pack]:
    """The chosen packs in catalogue order. Refuses any that this site does not have."""
    wanted = set(ids)
    offered = catalog.packs_for(site)
    if not wanted:
        raise sites.Invalid("Choose at least one group of checks")
    if wanted - {p.id for p in offered}:
        raise sites.Invalid("One of the chosen groups of checks is not available for this site")
    return [p for p in offered if p.id in wanted]
