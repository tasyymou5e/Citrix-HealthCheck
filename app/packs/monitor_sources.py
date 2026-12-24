"""Reads every trend source once and returns raw records. No rules here.

Records, as given to ctx.record(). A value that was not reported is None, never 0. Times are ISO text or
datetimes in UTC. Names and addresses are sent as read; app.trends.store hashes and masks them.

  session_latency  session_key, at, rtt_ms, latency_ms (one way), user, machine, delivery_group,
                   client_address, source ("session" or "machine_average")
  logon            logon_key, at (logon start), total_ms, phases {name in app.trends.PHASES: ms|None},
                   user, machine, delivery_group, client_address
  failure          failure_key, at, reason, machine, delivery_group
  probe            source, target ("host:port" or "host (ping)"), at, attempts, failures, p50_ms, p95_ms
  host_sample      host, at, metrics {name in HOST_METRICS: number|None}
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

from app.connect import tcp
from app.connect.odata import ODataClient
from app.context import Context
from app.models import RemoteError, Site
from app.packs.machines_probe import ping_times
from app.trends import percentile

log = logging.getLogger("citrix_health.monitor")

Reader = Callable[[str], Iterator[dict[str, Any]]]
Record = dict[str, Any]

APP_SERVER = "App server"
SAMPLE_SECONDS = 10
HISTORY = timedelta(days=30)
GROUPS: dict[str, tuple[str, ...]] = {
    "security": ("MsMpEng", "CSFalcon", "SentinelAgent"),
    "imprivata": ("ISXAgent", "Imprivata", "SSOManager"),
    "browser": ("msedge", "chrome"),
    "epic": ("Hyperdrive",),
}
HOST_METRICS: dict[str, str] = {
    "disk_read_ms": "Disk read time (ms)",
    "disk_write_ms": "Disk write time (ms)",
    "disk_queue": "Disk queue length",
    "cpu_percent": "Processor (%)",
    "memory_percent": "Memory in use (%)",
    "security_cpu": "Security agent processor (%)",
    "security_memory_mb": "Security agent memory (MB)",
    "imprivata_cpu": "Imprivata processor (%)",
    "imprivata_memory_mb": "Imprivata memory (MB)",
    "browser_count": "Browser processes",
    "browser_cpu": "Browser processor (%)",
    "browser_memory_mb": "Browser memory (MB)",
    "epic_count": "Epic processes",
    "epic_cpu": "Epic processor (%)",
    "epic_memory_mb": "Epic memory (MB)",
}
# ConnectionFailureEnumValue in the Citrix Monitor data model.
FAILURE_REASONS: dict[int, str] = {
    0: "Unknown",
    1: "None given",
    2: "Session preparation failed",
    3: "Registration timed out",
    4: "Connection timed out",
    5: "Licensing",
    6: "Ticketing",
    7: "Other",
    8: "General failure",
    9: "Maintenance mode",
    10: "Application disabled",
    11: "License feature refused",
    12: "No desktop available",
    13: "Session limit reached",
    14: "Protocol not allowed",
    15: "Resource unavailable",
    16: "Reconnecting to an active session is disabled",
    17: "No session to reconnect to",
    18: "Machine could not be started",
    19: "Refused",
    20: "Configuration set failure",
    21: "Too many instances in total",
    22: "Too many instances for this user",
    23: "Communication error",
    24: "Too many instances on this machine",
    25: "Too many instances for this entitlement",
    100: "No machine available",
    101: "Machine not working",
}
WHO = (
    "User($select=UserName),"
    "Machine($select=Name,DnsName;$expand=DesktopGroup($select=Name)),"
    "CurrentConnection($select=ClientAddress)"
)


def reader(ctx: Context) -> Reader:
    """The one place that chooses where Citrix Monitor data comes from."""

    def make() -> Reader:
        if ctx.site.kind == "cloud":
            if ctx.cloud is None:
                raise RemoteError("protocol", "A Citrix Cloud account is needed to read Citrix Monitor")
            client = importlib.import_module("app.connect.cloud").CloudClient(
                ctx.site, ctx.cloud, check_cancelled=ctx.check_cancelled
            )
            return lambda path: client.get(f"/monitorodata/{path}")
        if ctx.windows is None:
            raise RemoteError("protocol", "A Windows account is needed to read Citrix Monitor")
        return ODataClient(ctx.site, ctx.windows, check_cancelled=ctx.check_cancelled).get

    return ctx.cached("monitor_reader", make)


def phase_ms(start: str | None, end: str | None) -> int | None:
    """Milliseconds from start to end. None when either is missing or the end is before the start."""
    first, last = _time(start), _time(end)
    if first is None or last is None or last < first:
        return None
    return round((last - first).total_seconds() * 1000)


def _time(value: Any) -> datetime | None:
    try:
        found = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def _stamp(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _between(field: str, since: datetime, until: datetime) -> str:
    return f"{field} ge {_stamp(since)} and {field} lt {_stamp(until)}"


def _part(row: Any, name: str) -> dict[str, Any]:
    found = row.get(name) if isinstance(row, dict) else None
    return found if isinstance(found, dict) else {}


def _machine(row: dict[str, Any]) -> dict[str, Any]:
    machine = _part(row, "Machine")
    name = str(machine.get("Name") or machine.get("DnsName") or "")
    short = name.rsplit("\\", 1)[-1].split(".", 1)[0]
    return {"machine": short or None, "delivery_group": _part(machine, "DesktopGroup").get("Name") or None}


def _who(session: dict[str, Any], address: Any = None) -> dict[str, Any]:
    connection = _part(session, "CurrentConnection")
    return _machine(session) | {
        "user": _part(session, "User").get("UserName") or None,
        "client_address": address or connection.get("ClientAddress") or None,
    }


# Citrix Monitor ------------------------------------------------------------


def read_latency(ctx: Context, since: datetime, until: datetime) -> list[Record]:
    get = reader(ctx)
    query = f"SessionMetrics?$filter={_between('CollectedDate', since, until)}"
    expand = f"&$expand=Session($select=SessionKey;$expand={WHO})"
    try:
        rows = list(get(f"{query}&$select=Id,CollectedDate,IcaRttMS,IcaLatency,SessionId{expand}"))
    except RemoteError as err:
        if "HTTP 400" not in str(err):
            raise
        # An older version without IcaLatency refuses the field list. Without one, the field is just missing.
        rows = list(get(query + expand))
    records = []
    for row in rows:
        session = _part(row, "Session")
        key = session.get("SessionKey") or row.get("SessionId")
        if key and _time(row.get("CollectedDate")):
            records.append(
                _who(session)
                | {
                    "session_key": str(key),
                    "at": row["CollectedDate"],
                    "rtt_ms": row.get("IcaRttMS"),
                    "latency_ms": row.get("IcaLatency"),
                    "source": "session",
                }
            )
    return records


def read_history(ctx: Context, since: datetime, until: datetime) -> list[Record]:
    """Hourly machine averages, which Citrix keeps longer than session readings."""
    query = (
        f"ResourceUtilizationSummary?$filter={_between('SummaryDate', since, until)} and Granularity eq 60"
        "&$select=SummaryDate,MachineId,AvgIcaRttInMs"
        "&$expand=Machine($select=Name,DnsName;$expand=DesktopGroup($select=Name))"
    )
    records = []
    for row in reader(ctx)(query):
        where = _machine(row)
        name = where["machine"] or row.get("MachineId")
        if name and row.get("AvgIcaRttInMs") and _time(row.get("SummaryDate")):
            records.append(
                where
                | {
                    "session_key": f"machine:{name}",
                    "at": row["SummaryDate"],
                    "rtt_ms": row["AvgIcaRttInMs"],
                    "latency_ms": None,
                    "source": "machine_average",
                }
            )
    return records


def read_logons(ctx: Context, since: datetime, until: datetime) -> list[Record]:
    query = (
        f"Connections?$filter={_between('LogOnEndDate', since, until)} and IsReconnect eq false"
        "&$select=Id,LogOnStartDate,LogOnEndDate,BrokeringDuration,VMStartStartDate,VMStartEndDate,"
        "HdxStartDate,HdxEndDate,GpoStartDate,GpoEndDate,ProfileLoadStartDate,ProfileLoadEndDate,"
        "LogOnScriptsStartDate,LogOnScriptsEndDate,InteractiveStartDate,InteractiveEndDate,ClientAddress"
        f"&$expand=Session($select=SessionKey,LogOnDuration;$expand={WHO})"
    )
    phases = {
        "vm_start": "VMStart",
        "hdx": "Hdx",
        "gpo": "Gpo",
        "profile_load": "ProfileLoad",
        "logon_scripts": "LogOnScripts",
        "interactive": "Interactive",
    }
    records = []
    for row in reader(ctx)(query):
        session = _part(row, "Session")
        at = row.get("LogOnStartDate") or row.get("LogOnEndDate")
        if row.get("Id") is None or not _time(at):
            continue
        timed = {n: phase_ms(row.get(f"{f}StartDate"), row.get(f"{f}EndDate")) for n, f in phases.items()}
        records.append(
            _who(session, row.get("ClientAddress"))
            | {
                "logon_key": str(row["Id"]),
                "at": at,
                "total_ms": session.get("LogOnDuration"),
                "phases": {"brokering": row.get("BrokeringDuration")} | timed,
            }
        )
    return records


def read_failures(ctx: Context, since: datetime, until: datetime) -> list[Record]:
    query = (
        f"ConnectionFailureLogs?$filter={_between('FailureDate', since, until)}"
        "&$select=Id,FailureDate,ConnectionFailureEnumValue"
        "&$expand=Machine($select=Name,DnsName;$expand=DesktopGroup($select=Name))"
    )
    records = []
    for row in reader(ctx)(query):
        if row.get("Id") is None or not _time(row.get("FailureDate")):
            continue
        code = row.get("ConnectionFailureEnumValue")
        reason = "Unknown" if code is None else FAILURE_REASONS.get(code, f"Code {code}")
        records.append(
            _machine(row) | {"failure_key": str(row["Id"]), "at": row["FailureDate"], "reason": reason}
        )
    return records


# TCP and ping probes -------------------------------------------------------


def probe_pairs(ctx: Context) -> list[tuple[str, str]]:
    sources = ctx.site.get("probe_sources") or [APP_SERVER]
    return [(source, _target(t)) for source in sources for t in probe_targets(ctx.site)]


def probe_targets(site: Site) -> list[dict[str, Any]]:
    """Every address to probe. A target without a port is pinged."""
    return site.get("tcp_targets") + [{"host": host, "port": None} for host in site.get("ping_targets")]


def _target(target: dict[str, Any]) -> str:
    return f"{target['host']}:{target['port']}" if target["port"] else f"{target['host']} (ping)"


def _from_here(target: dict[str, Any]) -> list[float | None]:
    if target["port"]:
        return tcp.probe(target["host"], target["port"])
    return ping_times(target["host"], tcp.ATTEMPTS)


def read_probes(ctx: Context) -> dict[tuple[str, str], Record | RemoteError]:
    """One round of attempts for each source and target."""
    targets = {_target(t): t for t in probe_targets(ctx.site)}
    if not targets:
        return {}
    if not ctx.site.get("probe_sources"):
        found = ctx.map(lambda name: _from_here(targets[name]), targets)
        return {(APP_SERVER, name): _probe(APP_SERVER, name, times) for name, times in found}
    params = {
        "targets": [{"key": name, "host": t["host"], "port": t["port"]} for name, t in targets.items()],
        "attempts": tcp.ATTEMPTS,
        "timeout_ms": tcp.TIMEOUT_MS,
    }
    timeout = 60 + 25 * len(targets)
    results: dict[tuple[str, str], Record | RemoteError] = {}
    for source, rows in ctx.map(
        lambda source: ctx.ps.run(source, "tcp_probe", params, timeout),
        dict.fromkeys(ctx.site.get("probe_sources")),
    ):
        answers = rows if isinstance(rows, RemoteError) else {r.get("key"): r for r in rows}
        for name in targets:
            if isinstance(answers, RemoteError):
                results[source, name] = answers
                continue
            row = answers.get(name, {})
            times = (row.get("value") or {}).get("times")
            missing = RemoteError("script", str(row.get("error") or "The probe returned no result"))
            results[source, name] = _probe(source, name, times if times else missing)
    return results


def _probe(source: str, target: str, times: list[float | None] | RemoteError) -> Record | RemoteError:
    if isinstance(times, RemoteError):
        return times
    good = [t for t in times if t is not None]
    return {
        "source": source,
        "target": target,
        "at": datetime.now(UTC),
        "attempts": len(times),
        "failures": len(times) - len(good),
        "p50_ms": percentile(good, 0.5),
        "p95_ms": percentile(good, 0.95),
    }


# Session hosts -------------------------------------------------------------


def read_hosts(ctx: Context) -> dict[str, dict[str, dict[str, Any]] | RemoteError]:
    """For each host, {part: {"value": ...} or {"error": reason}}. Parts: disk, cpu, memory and the groups."""
    groups = {name: list(prefixes) for name, prefixes in GROUPS.items()}
    groups["epic"] += ctx.site.get("watched_processes")
    params = {
        "seconds": SAMPLE_SECONDS,
        "groups": [{"name": name, "prefixes": prefixes} for name, prefixes in groups.items()],
    }
    found = ctx.map(
        lambda host: ctx.ps.run(host, "host_sample", params, 120),
        dict.fromkeys(ctx.site.get("sampled_hosts")),
    )
    return {h: rows if isinstance(rows, RemoteError) else _host(rows) for h, rows in found}


def _host(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    given = {row.get("key"): row for row in rows}

    def read(key: str) -> dict[str, Any]:
        row = given.get(key, {})
        if row.get("value") is None:
            return {"error": str(row.get("error") or "The host returned no value")}
        return {"value": row["value"]}

    parts = {name: read(name) for name in ("disk", "cpu", "memory")}
    processors = read("processors")
    for name in GROUPS:
        part = read(f"group:{name}")
        if "value" in part:
            part = _group(part["value"], processors)
        parts[name] = part
    return parts


def _group(value: dict[str, Any], processors: dict[str, Any]) -> dict[str, Any]:
    """Process counters add up over processors, so 400% on 8 logical processors is 50% of the host."""
    if not processors.get("value"):
        reason = processors.get("error") or "The host reported no processors"
        return {"error": f"The number of processors could not be read: {reason}"}
    cpu = round(value["cpu_raw"] / processors["value"], 1)
    return {"value": {"count": value["count"], "cpu_percent": cpu, "memory_mb": value["memory_mb"]}}


def host_record(host: str, parts: dict[str, dict[str, Any]]) -> Record:
    disk = parts["disk"].get("value") or {}
    metrics: dict[str, Any] = {
        "disk_read_ms": disk.get("read_ms"),
        "disk_write_ms": disk.get("write_ms"),
        "disk_queue": disk.get("queue"),
        "cpu_percent": parts["cpu"].get("value"),
        "memory_percent": parts["memory"].get("value"),
    }
    for name in GROUPS:
        value = parts[name].get("value") or {}
        for metric, key in (("count", "count"), ("cpu", "cpu_percent"), ("memory_mb", "memory_mb")):
            if f"{name}_{metric}" in HOST_METRICS:
                metrics[f"{name}_{metric}"] = value.get(key)
    return {"host": host, "at": datetime.now(UTC), "metrics": metrics}


# One collection ------------------------------------------------------------


def collect_once(ctx: Context, since: dict[str, datetime], until: datetime) -> dict[str, str | None]:
    """One collection of every trend source through ctx.record(). Returns {source: None if ok, else reason}.

    `probes` and `hosts` are ok when nothing is set up, and when at least one of them could be read.
    """

    def latency() -> None:
        _record(ctx, "session_latency", read_latency(ctx, since["latency"], until))
        if until - since["latency"] >= timedelta(hours=24):
            _first_history(ctx, since["latency"], until)

    def probes() -> None:
        _record_some(ctx, "probe", read_probes(ctx))

    def hosts() -> None:
        found = {
            host: parts if isinstance(parts, RemoteError) else host_record(host, parts)
            for host, parts in read_hosts(ctx).items()
        }
        _record_some(ctx, "host_sample", found)

    steps: dict[str, Callable[[], None]] = {
        "latency": latency,
        "logons": lambda: _record(ctx, "logon", read_logons(ctx, since["logons"], until)),
        "failures": lambda: _record(ctx, "failure", read_failures(ctx, since["failures"], until)),
        "hosts": hosts,
        "probes": probes,
    }
    outcome: dict[str, str | None] = {}
    for source, step in steps.items():
        ctx.check_cancelled()
        try:
            step()
            outcome[source] = None
        except RemoteError as err:
            outcome[source] = str(err)
    return outcome


def _first_history(ctx: Context, first: datetime, until: datetime) -> None:
    """After a day or more without session readings, machine averages fill in. They are extra, so may fail."""
    try:
        _record(ctx, "session_latency", read_history(ctx, until - HISTORY, first))
    except RemoteError as err:
        log.warning("Machine averages could not be read (%s)", err.kind)


def _record(ctx: Context, kind: Any, records: list[Record]) -> None:
    for record in records:
        ctx.record(kind, record)


def _record_some(ctx: Context, kind: Any, found: dict[Any, Record | RemoteError]) -> None:
    good = [r for r in found.values() if not isinstance(r, RemoteError)]
    _record(ctx, kind, good)
    if found and not good:
        raise next(r for r in found.values() if isinstance(r, RemoteError))
