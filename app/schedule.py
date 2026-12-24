"""Timed work: trend collection, health runs, and daily clean-up."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import psycopg

from app import audit, catalog, logs, settings, sites
from app.context import Context, RemotePowerShell
from app.db import Database
from app.models import Cancelled, Observation, RecordKind, SignInRefused, Site
from app.routes.deps import Caller
from app.runs import (
    SAVED,
    RunConflict,
    RunEngine,
    RunRequest,
    StopSignal,
    choose_packs,
    credential,
    fault,
    needs,
)
from app.settings import Settings
from app.signin import NoWindowsAccount, SignInBlocked, SignInUnproven
from app.vault import Vault

log = logging.getLogger("citrix_health.schedule")
TICK_SECONDS = 15
LATEST_START = timedelta(minutes=60)  # a health run missed by more than this waits for its next time
FIRST_START = timedelta(minutes=2)  # for a schedule that never ran, so saving one late does not start it
FIRST_WINDOW = timedelta(hours=24)  # Citrix keeps session metrics for about a day
LONGEST_WINDOW = timedelta(days=7)
OVERLAP = timedelta(minutes=10)
MAINTAIN_AGAIN = timedelta(minutes=10)  # after daily work that failed
COLLECTION_SECONDS = 10 * 60
SCHEDULER = Caller("scheduler")
SOURCES = ("latency", "logons", "failures", "hosts", "probes")
RECORD_SOURCE: dict[str, str] = {
    "session_latency": "latency",
    "logon": "logons",
    "failure": "failures",
    "host_sample": "hosts",
    "probe": "probes",
}
NO_ACCOUNT = "Trending is off: save an account to turn it on"


def last_occurrence(schedule: dict[str, Any], zone: ZoneInfo, now: datetime) -> datetime | None:
    """The latest planned start at or before now, in UTC.

    A time skipped by the spring clock change runs once, an hour later on the clock. A time that comes twice
    in autumn runs at the first one only.
    """
    today = now.astimezone(zone).date()
    for back in range(8):
        day = today - timedelta(days=back)
        if day.weekday() not in (schedule["days"] or []):
            continue
        local = datetime.combine(day, schedule["at_time"]).replace(tzinfo=zone, fold=0)
        planned = local.astimezone(UTC)
        if planned <= now:
            return planned
    return None


class CollectionSink:
    """Stores trend records for one collection. Judged values are not kept."""

    def __init__(self, db: Database, site: Site, hash_key: bytes) -> None:
        self._db, self._site, self._hash_key = db, site, hash_key
        self._rows: dict[str, list[dict[str, Any]]] = {}
        self._lock = threading.Lock()
        self.saved: dict[str, int] = {}
        self.errors: dict[str, str] = {}

    def observation(self, obs: Observation) -> None:
        return None

    def progress(self, text: str) -> None:
        return None

    def record(self, kind: RecordKind, data: dict[str, Any]) -> None:
        with self._lock:
            self._rows.setdefault(kind, []).append(data)

    def save(self) -> None:
        from app import trends

        for kind, rows in self._rows.items():
            source = RECORD_SOURCE.get(kind)
            if source is None:
                continue
            try:
                with self._db.connection() as conn:
                    new = trends.store(conn, self._site, kind, rows, self._hash_key)  # type: ignore[arg-type]
                self.saved[source] = self.saved.get(source, 0) + new
            except (psycopg.OperationalError, psycopg.InterfaceError):
                raise
            except (psycopg.Error, ValueError, KeyError, TypeError, AttributeError) as err:
                log.error("Could not save %s records: %s", kind, fault(err))
                self.errors[source] = "The values could not be saved"


class Scheduler:
    def __init__(
        self,
        db: Database,
        settings_: Settings,
        vault: Vault,
        engine: RunEngine,
        recover: Callable[[], Any] | None = None,
    ) -> None:
        self._db = db
        self._recover = recover  # of the clean-ups
        self._settings = settings_
        self._vault = vault
        self._engine = engine
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._collecting: dict[int, StopSignal] = {}
        self._waiting: dict[int, datetime] = {}
        self._lock = threading.Lock()
        self._maintained: date | None = None
        self._unmarked: date | None = None
        self._maintain_next: datetime | None = None
        self._maintaining = threading.Lock()
        self._skipped: dict[int, tuple[datetime, str]] = {}

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="scheduler", daemon=True)
        self._thread.start()
        logs.note(log, logging.INFO, "The scheduler started", looks_every_seconds=TICK_SECONDS)

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            for signal in self._collecting.values():
                signal.set()
        if self._thread:
            self._thread.join(5)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick(datetime.now(UTC))
            except Exception as err:  # noqa: BLE001 - the scheduler must outlive any one failure
                log.error("Scheduler pass failed: %s", fault(err))
            self._stop.wait(TICK_SECONDS)

    def tick(self, now: datetime) -> None:
        """One pass. Starts whatever is due; each piece of work runs in its own thread."""
        self._engine.recover()
        if self._recover:
            try:
                self._recover()
            except Exception as err:  # noqa: BLE001 - the next pass tries again
                log.error("Cut-off clean-ups could not be put right: %s", fault(err))
        due = self._maintained != now.date() or self._unmarked == now.date()
        if due and (self._maintain_next is None or now >= self._maintain_next):
            self._maintain_next = now + MAINTAIN_AGAIN
            self._background(self._daily, now)
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT s.*, t.config, t.name AS site_name FROM schedules s JOIN sites t ON t.id = s.site_id"
                " WHERE s.enabled AND s.paused_reason IS NULL ORDER BY s.id"
            ).fetchall()
        for row in rows:
            with logs.about(SimpleNamespace(id=row["site_id"], name=row["site_name"])):
                try:
                    if row["kind"] == "collection":
                        self._collection_if_due(row, now)
                    else:
                        self._health_if_due(row, now)
                except Exception as err:  # noqa: BLE001 - one schedule must not stop the others
                    log.error("Schedule %s failed: %s", row["id"], fault(err))

    def _background(self, work: Callable[..., Any], *args: Any) -> None:
        def run() -> None:
            try:
                work(*args)
            except Exception as err:  # noqa: BLE001 - shown in the log; the next pass tries again
                log.error("%s failed: %s", getattr(work, "__name__", "Work"), fault(err))

        threading.Thread(target=logs.carry(run), daemon=True).start()

    def _skip(self, row: dict[str, Any], planned: datetime, why: str) -> None:
        """Says once for each planned start why it did not happen, not on every pass."""
        if self._skipped.get(row["id"]) == (planned, why):
            return
        self._skipped[row["id"]] = (planned, why)
        what = f"Planned health check not started: {why}"
        logs.note(log, logging.INFO, what, schedule=row["id"], planned=planned.isoformat())

    # Health runs ------------------------------------------------------------
    def _health_if_due(self, row: dict[str, Any], now: datetime) -> None:
        zone = ZoneInfo(row["config"].get("timezone") or "UTC")
        planned = last_occurrence(row, zone, now)
        if planned is None or (row["last_started"] and row["last_started"] >= planned):
            self._waiting.pop(row["id"], None)
            return
        late = now - planned
        seen = self._waiting.get(row["id"]) == planned
        if late > LATEST_START or (not row["last_started"] and not seen and late > FIRST_START):
            self._waiting.pop(row["id"], None)
            why = "the start was missed by too much" if row["last_started"] or late > LATEST_START else ""
            self._skip(row, planned, why or "the schedule is newer than this start")
            return
        self._waiting[row["id"]] = planned
        if self._engine.busy(row["site_id"]):  # the next pass tries again
            self._skip(row, planned, "the site already has a run, so it waits")
        else:
            self.start_health(row, now)

    def start_health(self, row: dict[str, Any], now: datetime) -> uuid.UUID | None:
        try:
            with self._db.connection() as conn:
                site = sites.load(conn, row["site_id"])
                packs = choose_packs(site, row["packs"])
                windows, cloud = self._accounts(conn, site, needs(site, packs))
        except (sites.AccountUnavailable, sites.Invalid) as err:
            self._pause(row["site_id"], row["id"], str(err))
            return None

        def after(run_id: uuid.UUID, status: str) -> None:
            self._after_health(row, run_id, status)

        request = RunRequest(
            site.id,
            tuple(p.id for p in packs),
            SAVED if windows else None,
            SAVED if cloud else None,
            SCHEDULER,
            "schedule",
        )
        try:
            run_id = self._engine.start(request, after)
            logs.note(log, logging.INFO, "Planned health check started", schedule=row["id"], run=run_id)
        except RunConflict as err:
            log.info("Planned health check not started: %s", err)
            return None
        except (sites.AccountUnavailable, sites.Invalid) as err:
            self._pause(row["site_id"], row["id"], str(err))
            return None
        except SignInBlocked as err:
            log.warning("Schedule %s was not started: %s", row["id"], err)
            run_id = None
        with self._db.connection() as conn:
            conn.execute("UPDATE schedules SET last_started = %s WHERE id = %s", (now, row["id"]))
        self._waiting.pop(row["id"], None)
        return run_id

    def _accounts(
        self, conn: psycopg.Connection[Any], site: Site, required: tuple[bool, bool]
    ) -> tuple[Any, Any]:
        """The saved accounts this work uses. Raises AccountUnavailable when one needs the person."""
        if site.kind == "demo":
            return None, None
        saved = {a["kind"] for a in sites.accounts(conn, site)}
        need_windows, need_cloud = required
        windows = cloud = None
        if need_windows or "windows" in saved:
            windows = credential(conn, self._vault, site, "windows", SAVED)
        if site.kind == "cloud" and (need_cloud or "cloud" in saved):
            cloud = credential(conn, self._vault, site, "cloud", SAVED)
        return windows, cloud

    def _pause(self, site_id: int, schedule_id: int, reason: str) -> None:
        with self._db.connection() as conn:
            conn.execute("UPDATE schedules SET paused_reason = %s WHERE id = %s", (reason, schedule_id))
            audit.record(
                conn,
                "schedule.paused",
                client=SCHEDULER.client,
                site_id=site_id,
                detail={"schedule_id": schedule_id, "reason": reason},
            )
        self._waiting.pop(schedule_id, None)
        logs.note(log, logging.WARNING, f"Schedule paused: {reason}", schedule=schedule_id)

    def _after_health(self, row: dict[str, Any], run_id: uuid.UUID, status: str) -> None:
        with self._db.connection() as conn:
            if status in ("done", "done_with_unknowns"):
                conn.execute("UPDATE schedules SET last_success = now() WHERE id = %s", (row["id"],))
            found = conn.execute(
                "SELECT count(*) AS n FROM results WHERE run_id = %s"
                " AND status IN ('warning', 'error', 'unknown')",
                (run_id,),
            ).fetchone()
            stored = settings.stored(conn)
        problems = status not in ("done", "cancelled") or bool(found and found["n"])
        wanted = row["send_report"] == "always" or (row["send_report"] == "problems" and problems)
        if wanted and status != "cancelled":
            if stored["mail"]["enabled"]:
                self._send("report.sent", run_id, row["site_id"], {"recipients": stored["mail"]["to"]})
            else:
                log.warning("Run %s has a report to send, but e-mail is off", run_id)
        if stored["syslog"]["enabled"]:
            self._send("syslog.sent", run_id, row["site_id"], {"server": stored["syslog"]["host"]})

    def after_manual(self, run_id: uuid.UUID, site_id: int, caller: Caller) -> None:
        """A run started by hand sends the same syslog messages as a planned one. Reports stay with schedules."""
        with self._db.connection() as conn:
            syslog = settings.stored(conn)["syslog"]
        if syslog["enabled"]:
            self._send("syslog.sent", run_id, site_id, {"server": syslog["host"]}, caller)

    def _send(
        self,
        event: str,
        run_id: uuid.UUID,
        site_id: int,
        detail: dict[str, Any],
        caller: Caller = SCHEDULER,
    ) -> None:
        from app import notify

        try:
            with self._db.connection() as conn:
                if event == "report.sent":
                    result = notify.send_report(conn, self._settings, run_id, self._vault)
                else:
                    result = notify.send_syslog(conn, self._settings, run_id)
            outcome = {"sent": bool(result.sent), "reason": result.reason}
            outcome |= getattr(result, "detail", None) or {}
        except Exception as err:  # noqa: BLE001 - a failed send is recorded as failed, never as sent
            log.error("Sending for run %s failed: %s", run_id, fault(err))
            outcome = {"sent": False, "reason": f"Sending failed ({type(err).__name__})"}
        if not outcome["sent"]:
            what = (
                "The report was not sent" if event == "report.sent" else "The results were not sent to syslog"
            )
            log.warning("%s. The audit trail says why", what)
        with self._db.connection() as conn:
            audit.record(
                conn,
                event,
                client=caller.client,
                operator=caller.operator,
                site_id=site_id,
                detail=detail | outcome | {"run_id": str(run_id)},
            )

    # Trend collection -------------------------------------------------------
    def _collection_if_due(self, row: dict[str, Any], now: datetime) -> None:
        every = timedelta(minutes=row["every_minutes"] or 5)
        # Half a pass of slack keeps a five-minute schedule at five minutes.
        if row["last_started"] and now - row["last_started"] < every - timedelta(seconds=TICK_SECONDS / 2):
            return
        self._background(self.collect, row, now)

    def collect(self, row: dict[str, Any], now: datetime) -> dict[str, str | None] | None:
        """One collection. Returns None when the previous one for this site is still running."""
        signal = StopSignal()
        with self._lock:
            if row["site_id"] in self._collecting or self._stop.is_set():
                log.info("Trend collection skipped: the previous one is still running")
                return None
            self._collecting[row["site_id"]] = signal
        try:
            return self._collect(row, now, signal)
        finally:
            with self._lock:
                self._collecting.pop(row["site_id"], None)

    def _collect(
        self, row: dict[str, Any], now: datetime, signal: StopSignal
    ) -> dict[str, str | None] | None:
        with self._db.connection() as conn:
            conn.execute("UPDATE schedules SET last_started = %s WHERE id = %s", (now, row["id"]))
            site = sites.load(conn, row["site_id"])
            starts = self._starts(conn, site.id, now)
        try:
            with self._db.connection() as conn:
                required = (site.kind == "onprem", site.kind == "cloud")
                windows, cloud = self._accounts(conn, site, required)
                if site.kind != "demo":
                    names = [c.username if c is windows else c.client_id for c in (windows, cloud) if c]
                    audit.record(
                        conn,
                        "account.used",
                        client=SCHEDULER.client,
                        account=" and ".join(names),
                        site_id=site.id,
                        detail={"purpose": "trend collection", "schedule_id": row["id"]},
                    )
        except sites.AccountUnavailable as err:
            text = str(err)
            self._pause(site.id, row["id"], NO_ACCOUNT if text.startswith("No ") else text)
            return None
        start = time.perf_counter()
        log.debug("Trend collection started")
        sink = CollectionSink(self._db, site, self._settings.hash_key)
        signal.start_clock(COLLECTION_SECONDS)
        outcome = self._read_sources(site, windows, cloud, sink, signal, starts, now)
        try:
            sink.save()
        except psycopg.Error as err:
            log.error("A collection could not be saved: %s", fault(err))
            outcome = {source: "The database was not available" for source in SOURCES}
        outcome |= sink.errors
        self._save_collection(row, site.id, starts, now, outcome, sink.saved)
        failed = {source: reason for source, reason in outcome.items() if reason}
        what = f"Trend collection finished, {len(failed)} of {len(outcome)} sources failed"
        logs.note(
            log,
            logging.WARNING if failed else logging.INFO,
            what if failed else "Trend collection finished",
            logs.since(start),
            schedule=row["id"],
            rows_saved=sink.saved,
            failed=failed or None,
        )
        return outcome

    def _read_sources(
        self,
        site: Site,
        windows: Any,
        cloud: Any,
        sink: CollectionSink,
        signal: StopSignal,
        starts: dict[str, datetime],
        now: datetime,
    ) -> dict[str, str | None]:
        ps: RemotePowerShell = NoWindowsAccount()

        def check() -> None:
            if signal.is_set():
                raise Cancelled

        try:
            if windows:
                if site.kind == "onprem" and not sites.sign_in_targets(site):
                    raise SignInUnproven("The site has no servers to read from")
                ps = self._engine.sign_in.windows(site, windows, SCHEDULER, check)
            if cloud:
                self._engine.sign_in.cloud(site, cloud, SCHEDULER, check)
            ctx = Context(site, sink, ps, windows, cloud, signal)
            if site.kind == "demo":
                return self._read_demo(ctx)
            from app.packs import monitor

            since = {source: start - OVERLAP for source, start in starts.items()}
            return dict(monitor.collect_once(ctx, since, now))
        except (SignInRefused, SignInBlocked, SignInUnproven) as err:
            reason = str(err)
        except Cancelled:
            reason = "It took too long" if signal.out_of_time else "The app stopped during this collection"
        except Exception as err:  # noqa: BLE001 - a failed collection is saved as failed, with a reason
            log.error("Collection for site %s failed: %s", site.id, fault(err))
            reason = "It took too long" if signal.out_of_time else f"Collection failed ({type(err).__name__})"
        return dict.fromkeys(SOURCES, reason)

    @staticmethod
    def _read_demo(ctx: Context) -> dict[str, str | None]:
        from app import demo

        for name in ("network", "logons", "hosts"):
            demo.collect(ctx, catalog.all_packs()[name])
        return dict.fromkeys(SOURCES)

    @staticmethod
    def _starts(conn: psycopg.Connection[Any], site_id: int, now: datetime) -> dict[str, datetime]:
        """Each source continues where it last succeeded, so a failed collection is caught up later."""
        rows = conn.execute(
            "SELECT source, max(window_end) AS until FROM collections"
            " WHERE site_id = %s AND status = 'ok' GROUP BY source",
            (site_id,),
        ).fetchall()
        last = {r["source"]: r["until"] for r in rows}
        return {s: max(last.get(s, now - FIRST_WINDOW), now - LONGEST_WINDOW) for s in SOURCES}

    def _save_collection(
        self,
        row: dict[str, Any],
        site_id: int,
        starts: dict[str, datetime],
        now: datetime,
        outcome: dict[str, str | None],
        saved: dict[str, int],
    ) -> None:
        with self._db.connection() as conn:
            for source, reason in outcome.items():
                conn.execute(
                    "INSERT INTO collections (site_id, source, window_start, window_end, status, rows, error)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (
                        site_id,
                        source,
                        min(starts.get(source, now), now),
                        now,
                        "failed" if reason else "ok",
                        saved.get(source, 0),
                        reason[:500] if reason else None,
                    ),
                )
            if outcome and not any(outcome.values()):
                conn.execute("UPDATE schedules SET last_success = %s WHERE id = %s", (now, row["id"]))

    # Daily work -------------------------------------------------------------
    def _daily(self, now: datetime) -> None:
        if self._maintaining.locked():
            return
        if self._maintained != now.date():
            self.maintain(now)
        else:
            self._mark(now)

    def _mark(self, now: datetime) -> None:
        """Write the daily audit mark. A failure is recorded once a day and must not stop the clean-up."""
        try:
            with self._db.connection() as conn:
                audit.anchor(conn, self._settings.anchor_dir, now)
        except psycopg.Error:
            raise
        except Exception as err:  # noqa: BLE001 - whatever is wrong with the file, the rest must go on
            log.error("The daily audit mark was not written: %s", fault(err))
            if self._unmarked == now.date():
                return
            why = "could not be read or written" if isinstance(err, OSError) else "is damaged"
            with self._db.connection() as conn:
                audit.record(
                    conn,
                    "audit.mark_failed",
                    client=SCHEDULER.client,
                    detail={"reason": f"The file of daily audit marks {why}"},
                )
            self._unmarked = now.date()
        else:
            self._unmarked = None

    def maintain(self, now: datetime) -> None:
        """The audit mark first, whatever else fails. Then summaries, then deletion. Audit entries stay."""
        with self._maintaining, logs.timed(log, "Daily clean-up finished", logging.INFO) as found:
            self._mark(now)

            from app import trends

            with self._db.connection() as conn:
                keep = settings.stored(conn)["retention"]
            with self._db.connection() as conn:
                trends.rollup(conn, now.replace(minute=0, second=0, microsecond=0))
            with self._db.connection() as conn:
                trends.purge(conn, keep["raw_days"], keep["hourly_months"])
                conn.execute("DELETE FROM logon_refusals WHERE at < now() - interval '7 days'")
                months = keep["hourly_months"]
                conn.execute(
                    "DELETE FROM collections WHERE window_end < now() - %s * interval '1 month'", (months,)
                )
                runs = conn.execute(
                    "DELETE FROM runs WHERE status NOT IN ('queued', 'running')"
                    " AND started_at < now() - %s * interval '1 month'",
                    (keep["run_months"],),
                ).rowcount
                audit.record(
                    conn, "data.cleaned", client=SCHEDULER.client, detail={"runs_deleted": runs, "kept": keep}
                )
            self._maintained = now.date()
            found |= {"runs_deleted": runs, "kept": keep}
