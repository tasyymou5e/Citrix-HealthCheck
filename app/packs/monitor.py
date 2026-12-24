"""Network, logon and session host checks, and the collection behind the Trends page."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, time, timedelta
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo

from app.context import Context
from app.judge import show
from app.models import Check, Judge, Pack, RemoteError, Verdict
from app.packs.monitor_sources import (
    HOST_METRICS,
    collect_once,
    host_record,
    phase_ms,
    probe_pairs,
    probe_targets,
    read_failures,
    read_hosts,
    read_latency,
    read_logons,
    read_probes,
)
from app.trends import LIMITS, PHASES, classify_session, mask_address, percentile

__all__ = ["CHECKS", "HOST_METRICS", "PACKS", "collect_once", "phase_ms"]

BOTH = frozenset({"onprem", "cloud"})
PERIOD = timedelta(hours=24)
LISTED = 200
WORST = 10
ALL_SESSIONS = "All sessions"
ALL_LOGONS = "All logons"
THIS_RUN = "This run"
MANUAL = "Manual step: read the HDX Insight values in NetScaler Console. See the Guidance page."

# Judges --------------------------------------------------------------------


def _limits(*names: str) -> dict[str, Any]:
    return {name: LIMITS[name] for name in names}


def _ms(value: Any) -> str:
    return "not read" if value is None else f"{float(value):,.0f} ms"


def _seconds(value: Any) -> str:
    return "not read" if value is None else f"{float(value) / 1000:,.1f} s"


def judge_rtt(value: Any, t: dict[str, Any]) -> Verdict:
    line = float(t["rtt_slow_ms"])
    if isinstance(value, dict):
        text = (
            f"P50 {_ms(value['p50'])}, P95 {_ms(value['p95'])}, P99 {_ms(value['p99'])} "
            f"over {value['sessions']:,} sessions"
        )
        if value["sessions"] > value["listed"]:
            text += f". The slowest {value['listed']:,} are listed"
        return Verdict("warning" if value["p95"] >= line else "ok", text)
    slow = float(value) >= line
    return Verdict("warning" if slow else "ok", _ms(value) + (" (slow)" if slow else ""))


def judge_latency(value: Any, t: dict[str, Any]) -> Verdict:
    line = float(t["network_slow_ms"])
    if isinstance(value, dict):
        text = f"P50 {_ms(value['p50'])}, P95 {_ms(value['p95'])} there and back, {value['count']:,} sessions"
        if value["unusable"]:
            text += f". {value['unusable']:,} sessions gave no usable reading"
        return Verdict("warning" if value["p95"] >= line else "ok", text)
    if not 0 < float(value) < float(t["latency_unusable_ms"]):
        return Verdict("unknown", f"Citrix reported {show(value)}, which is not a usable reading")
    trip = 2 * float(value)
    text = f"{_ms(trip)} there and back"
    if trip >= line:
        return Verdict("warning", f"{text}: points to the network")
    return Verdict(
        "ok", f"{text}: does not point to the network" if trip < float(t["network_fast_ms"]) else text
    )


CAUSES = {
    "network": "Slow: the network",
    "host": "Slow: the session host",
    "mixed": "Slow: network and session host",
}


def judge_cause(value: Any, t: dict[str, Any]) -> Verdict:
    if "slow" in value:
        parts = ", ".join(f"{name} {value[name]:,}" for name in ("network", "host", "mixed", "unknown"))
        return Verdict(
            "info", f"{value['slow']:,} slow sessions: {parts}" if value["slow"] else "No slow sessions"
        )
    names = ("rtt_slow_ms", "network_slow_ms", "network_fast_ms", "latency_unusable_ms")
    cause = classify_session(value["rtt_ms"], value["latency_ms"], *(float(t[n]) for n in names))
    if cause == "ok":
        return Verdict("ok", "Not slow")
    if cause == "unknown":
        return Verdict("unknown", "The session is slow, but Citrix gave no usable network time")
    return Verdict("warning", CAUSES[cause])


def judge_spread(value: Any, _t: dict[str, Any]) -> Verdict:
    return Verdict("info", f"P50 {_ms(value['p50'])}, P95 {_ms(value['p95'])}, {value['count']:,} readings")


def judge_probe_time(value: Any, _t: dict[str, Any]) -> Verdict:
    if value["p50_ms"] is None:
        what = "No ping was answered" if value.get("ping") else "No connection succeeded"
        return Verdict("unknown", f"{what}, so there is no time to show")
    return Verdict("info", f"P50 {value['p50_ms']:.1f} ms, P95 {value['p95_ms']:.1f} ms")


def judge_probe_failures(value: Any, _t: dict[str, Any]) -> Verdict:
    failed, tried = int(value["failures"]), int(value["attempts"])
    if tried <= 0:
        return Verdict("unknown", "No connection was tried")
    if value.get("ping") and failed == tried:
        return Verdict("unknown", f"None of {tried} pings was answered. A firewall may block ping")
    what = "pings got no reply" if value.get("ping") else "connections failed"
    text = f"{failed} of {tried} {what} ({100 * failed / tried:.0f}%)"
    if failed == tried:
        return Verdict("error", text)
    return Verdict("warning" if failed else "ok", text)


def judge_failures(value: Any, _t: dict[str, Any]) -> Verdict:
    count = int(value)
    return Verdict("info", f"{count:,} failed connections" if count else "No failed connections")


def judge_coverage(value: Any, t: dict[str, Any]) -> Verdict:
    done, expected = int(value["collected"]), int(value["expected"])
    if expected <= 0:
        return Verdict("unknown", "Nothing was collected")
    percent = 100 * done / expected
    text = f"{done} of {expected} collections worked ({percent:.0f}%)"
    if percent < float(t["coverage_min_percent"]):
        return Verdict("unknown", f"{text}. That is too few for a verdict")
    return Verdict("ok", text)


def judge_logons(value: Any, t: dict[str, Any]) -> Verdict:
    if not value["count"]:
        return Verdict("info", "No logons")
    text = f"P50 {_seconds(value['p50_ms'])}, P95 {_seconds(value['p95_ms'])}"
    if "p99_ms" in value:
        text += f", P99 {_seconds(value['p99_ms'])}"
    line = float(t["logon_slow_seconds"])
    text += f", {value['count']:,} logons, {value['slow']:,} slow"
    return Verdict("warning" if value["p95_ms"] > 1000 * line else "ok", text)


def judge_phase(value: Any, _t: dict[str, Any]) -> Verdict:
    return Verdict(
        "info", f"P50 {_seconds(value['p50_ms'])}, P95 {_seconds(value['p95_ms'])}, {value['count']:,} logons"
    )


def judge_slowest_phase(value: Any, _t: dict[str, Any]) -> Verdict:
    timed = {name: ms for name, ms in value.items() if ms is not None}
    if not timed:
        return Verdict("unknown", "Citrix reported no phase times")
    slowest = max(timed, key=lambda name: timed[name])
    text = f"{PHASES.get(slowest, slowest)}, {_seconds(timed[slowest])} at P95"
    missing = [PHASES.get(name, name).lower() for name in value if value[name] is None]
    return Verdict("info", text + (f". Not reported: {', '.join(missing)}" if missing else ""))


def judge_disk(value: Any, t: dict[str, Any]) -> Verdict:
    read, write = value["read_ms"], value["write_ms"]
    if read is None and write is None:
        return Verdict("info", "The disks were idle during the sample")
    parts = [f"{n} {v:.1f} ms" for n, v in (("Read", read), ("write", write)) if v is not None]
    worst = max(v for v in (read, write) if v is not None)
    return Verdict("error" if worst > float(t["disk_latency_ms"]) else "ok", ", ".join(parts).capitalize())


def judge_processes(nothing: str) -> Judge:
    def judge(value: Any, _t: dict[str, Any]) -> Verdict:
        if not value["count"]:
            return Verdict("info", nothing)
        plural = "" if value["count"] == 1 else "es"
        text = f"{value['count']} process{plural}, {value['cpu_percent']:g}% processor"
        return Verdict("info", f"{text}, {value['memory_mb']:,.0f} MB memory")

    return judge


def judge_number(unit: str) -> Judge:
    return lambda value, _t: Verdict("info", f"{float(value):g}{unit}")


# Checks --------------------------------------------------------------------


def _check(
    check_id: str, title: str, judge: Judge, doc: str, unit: str = "", limits: tuple[str, ...] = ()
) -> Check:
    return Check(check_id, title, BOTH, judge, unit, doc, _limits(*limits))


SESSION = f'Entity: "machine|user|session key", or "{ALL_SESSIONS}"'
PHASE_DOC = (
    f'dict {{"count": int, "p50_ms": number, "p95_ms": number}} over the logons that have this phase. '
    f'Entity: "{ALL_LOGONS}". Failed when no logon has it'
)
PROCESS_DOC = (
    'dict {"count": int processes, "cpu_percent": number, percent of the whole host (process counters divided '
    'by logical processors), "memory_mb": number}. count 0 means none is running. Entity: host name'
)
CLASSIFY = ("rtt_slow_ms", "network_slow_ms", "network_fast_ms", "latency_unusable_ms")

NETWORK = (
    _check(
        "NET-01",
        "ICA round trip",
        judge_rtt,
        "number, median IcaRttMS of the session over the last 24 hours, in ms; for all sessions a dict "
        '{"p50","p95","p99": ms, "sessions": int, "listed": int entities listed, the slowest first}. '
        + SESSION,
        "ms",
        ("rtt_slow_ms",),
    ),
    _check(
        "NET-02",
        "Network latency",
        judge_latency,
        "number, median IcaLatency of the session in ms, one way as Citrix reports it, over usable readings; "
        "0, or 64000 and above, when no reading was usable; failed when never reported. For all sessions a "
        'dict {"p50","p95": ms there and back, "count": int usable sessions, "unusable": int}. ' + SESSION,
        "ms",
        ("network_slow_ms", "network_fast_ms", "latency_unusable_ms"),
    ),
    _check(
        "NET-03",
        "Slow-session cause",
        judge_cause,
        'dict {"rtt_ms": number, "latency_ms": number|None one way}; for all sessions a dict '
        '{"slow","network","host","mixed","unknown": int sessions}. ' + SESSION,
        limits=CLASSIFY,
    ),
    _check(
        "NET-04",
        "Latency by client subnet",
        judge_spread,
        'dict {"count": int readings, "p50","p95": round trip ms}. Entity: the /24 (IPv6: /64) subnet; '
        "the ten worst by P95",
        "ms",
    ),
    _check(
        "NET-05",
        "Latency by machine and delivery group",
        judge_spread,
        'dict {"count": int readings, "p50","p95": round trip ms}. Entity: "Machine <name>" or '
        '"Delivery group <name>"; the ten worst of each by P95',
        "ms",
    ),
    _check(
        "NET-06",
        "Probe time",
        judge_probe_time,
        'dict {"p50_ms","p95_ms": number, None when every attempt failed; "ping": True for a ping}. '
        'Entity: "source to host:port" or "source to host (ping)"',
        "ms",
    ),
    _check(
        "NET-07",
        "Probe failures",
        judge_probe_failures,
        'dict {"attempts": int, "failures": int; "ping": True for a ping}. Entity: as NET-06',
    ),
    _check(
        "NET-08",
        "Failed connections",
        judge_failures,
        'int, failed connections in the last 24 hours. Entity: the reason; "All connections" with 0 when none',
    ),
    _check(
        "NET-09",
        "Coverage",
        judge_coverage,
        f'dict {{"collected": int, "expected": int}} reads of latency, logons and failures. Entity: "{THIS_RUN}". '
        "Coverage over a longer period is on the Trends page, where slow_samples_min, the fewest slow readings "
        "for a verdict, applies too",
        "%",
        ("coverage_min_percent", "slow_samples_min"),
    ),
    _check(
        "NET-10",
        "NetScaler WAN and data centre latency",
        judge_number(" ms"),
        'number, ms. Never collected: always not applicable with the manual step. Entity: "NetScaler"',
        "ms",
    ),
)
LOGON_DOC = '{"count": int, "p50_ms","p95_ms": number, "slow": int over the limit}'
LOGONS = (
    _check(
        "LOG-01",
        "Logon duration",
        judge_logons,
        f'dict {LOGON_DOC} plus "p99_ms", from LogOnDuration over the last 24 hours. Entity: "{ALL_LOGONS}"',
        "ms",
        ("logon_slow_seconds",),
    ),
    _check("LOG-02", "Brokering", judge_phase, PHASE_DOC, "ms"),
    _check("LOG-03", "VM start", judge_phase, PHASE_DOC, "ms"),
    _check("LOG-04", "HDX connection", judge_phase, PHASE_DOC, "ms"),
    _check("LOG-05", "Group policy", judge_phase, PHASE_DOC, "ms"),
    _check("LOG-06", "Profile load", judge_phase, PHASE_DOC, "ms"),
    _check("LOG-07", "Logon scripts", judge_phase, PHASE_DOC, "ms"),
    _check("LOG-08", "Interactive session", judge_phase, PHASE_DOC, "ms"),
    _check(
        "LOG-09",
        "Slowest phase",
        judge_slowest_phase,
        f"dict {{phase: P95 ms, or None when never reported}} with the phases {', '.join(PHASES)}. "
        f'Entity: "{ALL_LOGONS}"',
        "ms",
    ),
    _check(
        "LOG-10",
        "Shift windows",
        judge_logons,
        f'dict {LOGON_DOC}; the times are None when count is 0. Entity: the window, "06:30-07:30", in site time',
        "ms",
        ("logon_slow_seconds",),
    ),
    _check(
        "LOG-11",
        "Slowest users",
        judge_phase,
        'dict {"count": int logons, "p50_ms","p95_ms": number}. Entity: user name; the ten slowest by P95',
        "ms",
    ),
)
HOSTS = (
    _check(
        "HST-01",
        "Disk read and write latency",
        judge_disk,
        'dict {"read_ms","write_ms": average ms for each operation, None when there was none}. Entity: host name',
        "ms",
        ("disk_latency_ms",),
    ),
    _check(
        "HST-02", "Security agent CPU", judge_processes("No known security agent is running"), PROCESS_DOC
    ),
    _check(
        "HST-03", "Imprivata process use", judge_processes("No Imprivata process is running"), PROCESS_DOC
    ),
    _check("HST-04", "Browser process use", judge_processes("No browser is running"), PROCESS_DOC),
    _check(
        "HST-05", "Epic Hyperdrive process use", judge_processes("No Epic process is running"), PROCESS_DOC
    ),
    _check("HST-06", "Host CPU", judge_number("%"), "number, percent in use. Entity: host name", "%"),
    _check("HST-07", "Host memory", judge_number("%"), "number, percent in use. Entity: host name", "%"),
    _check("HST-08", "Disk queue length", judge_number(""), "number, average length. Entity: host name"),
)
CHECKS = NETWORK + LOGONS + HOSTS
SESSION_CHECKS = ("NET-01", "NET-02", "NET-03", "NET-04", "NET-05")
PROBE_CHECKS = ("NET-06", "NET-07")
PHASE_CHECKS = dict(
    zip(PHASES, ("LOG-02", "LOG-03", "LOG-04", "LOG-05", "LOG-06", "LOG-07", "LOG-08"), strict=True)
)
PROCESS_CHECKS = {"security": "HST-02", "imprivata": "HST-03", "browser": "HST-04", "epic": "HST-05"}

# Network -------------------------------------------------------------------


def _number(value: Any) -> float | None:
    return None if isinstance(value, bool) or not isinstance(value, int | float) else float(value)


def _spread(values: list[float]) -> dict[str, Any]:
    return {"count": len(values), "p50": percentile(values, 0.5), "p95": percentile(values, 0.95)}


def _worst(ctx: Context, check: str, groups: dict[str, list[float]], label: str = "") -> int:
    figures = {name: _spread(values) for name, values in groups.items()}
    for name in sorted(figures, key=lambda n: (-figures[n]["p95"], n))[:WORST]:
        ctx.observe(check, f"{label}{name}", figures[name])
    return len(figures)


def _sessions(ctx: Context, records: list[dict[str, Any]]) -> None:
    readings = [r for r in records if (_number(r["rtt_ms"]) or 0) > 0]
    if not readings:
        if records:
            reason = f"Citrix returned {len(records):,} session reading{'' if len(records) == 1 else 's'}"
            ctx.failed(SESSION_CHECKS, ALL_SESSIONS, f"{reason}, but no usable round trip time")
            return
        ctx.na(SESSION_CHECKS, ALL_SESSIONS, "Citrix has no session readings for the last 24 hours")
        return
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in readings:
        grouped[record["session_key"]].append(record)
    unusable_at = float(ctx.threshold("latency_unusable_ms", LIMITS["latency_unusable_ms"]))
    rows = [_session(key, some, unusable_at) for key, some in grouped.items()]
    rows.sort(key=lambda r: (-r["rtt"], r["entity"]))
    for row in rows[:LISTED]:
        ctx.observe("NET-01", row["entity"], row["rtt"])
        if row["latency"] is None:
            ctx.failed("NET-02", row["entity"], "Citrix reported no network latency for this session")
        else:
            ctx.observe("NET-02", row["entity"], row["latency"])
        ctx.observe("NET-03", row["entity"], {"rtt_ms": row["rtt"], "latency_ms": row["latency"]})
    _all_sessions(ctx, rows)
    _groups(ctx, readings)


def _session(key: str, some: list[dict[str, Any]], unusable_at: float) -> dict[str, Any]:
    last = some[-1]
    latencies = [n for r in some if (n := _number(r["latency_ms"])) is not None]
    usable = [n for n in latencies if 0 < n < unusable_at]
    return {
        "entity": f"{last['machine'] or 'Unknown machine'}|{last['user'] or 'Unknown user'}|{key}",
        "rtt": median(float(r["rtt_ms"]) for r in some),
        "latency": median(usable) if usable else (latencies[-1] if latencies else None),
        "usable": bool(usable),
    }


def _all_sessions(ctx: Context, rows: list[dict[str, Any]]) -> None:
    times = [r["rtt"] for r in rows]
    figures = _spread(times)
    ctx.observe(
        "NET-01",
        ALL_SESSIONS,
        {
            "p50": figures["p50"],
            "p95": figures["p95"],
            "p99": percentile(times, 0.99),
            "sessions": len(rows),
            "listed": min(len(rows), LISTED),
        },
    )
    trips = [2 * r["latency"] for r in rows if r["usable"]]
    if trips:
        ctx.observe("NET-02", ALL_SESSIONS, _spread(trips) | {"unusable": len(rows) - len(trips)})
    else:
        ctx.failed("NET-02", ALL_SESSIONS, "Citrix reported no usable network latency")
    limits = [
        float(ctx.threshold(n, LIMITS[n]))
        for n in ("rtt_slow_ms", "network_slow_ms", "network_fast_ms", "latency_unusable_ms")
    ]
    causes = Counter(classify_session(r["rtt"], r["latency"], *limits) for r in rows)
    counts = {name: causes[name] for name in ("network", "host", "mixed", "unknown")}
    ctx.observe("NET-03", ALL_SESSIONS, {"slow": sum(counts.values())} | counts)


def _groups(ctx: Context, readings: list[dict[str, Any]]) -> None:
    subnets: dict[str, list[float]] = defaultdict(list)
    machines: dict[str, list[float]] = defaultdict(list)
    groups: dict[str, list[float]] = defaultdict(list)
    for record in readings:
        for name, into in (
            (mask_address(record["client_address"]), subnets),
            (record["machine"], machines),
            (record["delivery_group"], groups),
        ):
            if name:
                into[name].append(float(record["rtt_ms"]))
    if not _worst(ctx, "NET-04", subnets):
        ctx.failed("NET-04", ALL_SESSIONS, "Citrix reported no client addresses")
    if not _worst(ctx, "NET-05", machines, "Machine ") + _worst(ctx, "NET-05", groups, "Delivery group "):
        ctx.failed("NET-05", ALL_SESSIONS, "Citrix reported no machine names")


def _probes(ctx: Context) -> None:
    if not probe_targets(ctx.site):
        ctx.na(PROBE_CHECKS, "Probes", "No probe targets are set for this site")
        return
    found = read_probes(ctx)
    for source, target in dict.fromkeys(probe_pairs(ctx)):
        entity, result = f"{source} to {target}", found[source, target]
        if isinstance(result, RemoteError):
            ctx.failed(PROBE_CHECKS, entity, result)
            continue
        ctx.record("probe", result)
        kind = {"ping": True} if target.endswith("(ping)") else {}
        ctx.observe("NET-06", entity, {"p50_ms": result["p50_ms"], "p95_ms": result["p95_ms"]} | kind)
        ctx.observe("NET-07", entity, {"attempts": result["attempts"], "failures": result["failures"]} | kind)


def _read(ctx: Context, kind: Any, read: Callable[..., list[dict[str, Any]]]) -> list[dict] | RemoteError:
    """One source for the last 24 hours, read once a run and also kept for the Trends page."""
    until = ctx.cached("monitor_until", lambda: datetime.now(UTC))

    def fetch() -> list[dict[str, Any]]:
        records = read(ctx, until - PERIOD, until)
        for record in records:
            ctx.record(kind, record)
        return records

    try:
        return ctx.cached(f"monitor_{kind}", fetch)
    except RemoteError as err:
        return err


def collect_network(ctx: Context) -> None:
    ctx.progress("Reading session round trip times")
    latency = _read(ctx, "session_latency", read_latency)
    if isinstance(latency, RemoteError):
        ctx.failed(SESSION_CHECKS, ALL_SESSIONS, latency)
    else:
        _sessions(ctx, latency)
    ctx.progress("Reading failed connections")
    failures = _read(ctx, "failure", read_failures)
    if isinstance(failures, RemoteError):
        ctx.failed("NET-08", "All connections", failures)
    else:
        reasons = Counter(f["reason"] for f in failures) or {"All connections": 0}
        for reason, count in reasons.items():
            ctx.observe("NET-08", reason, count)
    logons = _read(ctx, "logon", read_logons)
    done = [r for r in (latency, failures, logons) if not isinstance(r, RemoteError)]
    ctx.observe("NET-09", THIS_RUN, {"collected": len(done), "expected": 3})
    ctx.progress("Testing TCP connections")
    _probes(ctx)
    ctx.na("NET-10", "NetScaler", MANUAL)


# Logons --------------------------------------------------------------------


def _durations(values: list[float], slow_ms: float) -> dict[str, Any]:
    return {
        "count": len(values),
        "p50_ms": percentile(values, 0.5),
        "p95_ms": percentile(values, 0.95),
        "slow": sum(v > slow_ms for v in values),
    }


def _in_window(clock: time, window: str) -> bool:
    first, last = (time.fromisoformat(part.strip()) for part in window.split("-"))
    return first <= clock < last if first <= last else clock >= first or clock < last


def _clock(at: Any, zone: ZoneInfo) -> time:
    found = datetime.fromisoformat(at) if isinstance(at, str) else at
    return (found if found.tzinfo else found.replace(tzinfo=UTC)).astimezone(zone).time()


def collect_logons(ctx: Context) -> None:
    ctx.progress("Reading logon times")
    records = _read(ctx, "logon", read_logons)
    ids = [c.id for c in LOGONS]
    if isinstance(records, RemoteError):
        ctx.failed(ids, ALL_LOGONS, records)
        return
    if not records:
        ctx.na(ids, ALL_LOGONS, "There were no logons in the last 24 hours")
        return
    timed = [(r, ms) for r in records if (ms := _number(r["total_ms"])) is not None]
    if timed:
        _totals(ctx, timed)
    else:
        ctx.failed(("LOG-01", "LOG-10", "LOG-11"), ALL_LOGONS, "Citrix reported no logon durations")
    _phases(ctx, records)


def _totals(ctx: Context, timed: list[tuple[dict[str, Any], float]]) -> None:
    slow_ms = 1000 * float(ctx.threshold("logon_slow_seconds", LIMITS["logon_slow_seconds"]))
    values = [ms for _, ms in timed]
    ctx.observe("LOG-01", ALL_LOGONS, _durations(values, slow_ms) | {"p99_ms": percentile(values, 0.99)})
    zone = ZoneInfo(ctx.site.get("timezone"))
    for window in dict.fromkeys(ctx.site.get("shift_windows")):
        inside = [ms for r, ms in timed if _in_window(_clock(r["at"], zone), window)]
        ctx.observe("LOG-10", window, _durations(inside, slow_ms))
    if not ctx.site.get("shift_windows"):
        ctx.na("LOG-10", ALL_LOGONS, "No shift windows are set for this site")
    users: dict[str, list[float]] = defaultdict(list)
    for record, ms in timed:
        if record["user"]:
            users[record["user"]].append(ms)
    figures = {
        name: {"count": len(v), "p50_ms": percentile(v, 0.5), "p95_ms": percentile(v, 0.95)}
        for name, v in users.items()
    }
    for name in sorted(figures, key=lambda n: (-(figures[n]["p95_ms"] or 0), n))[:WORST]:
        ctx.observe("LOG-11", name, figures[name])
    if not figures:
        ctx.failed("LOG-11", ALL_LOGONS, "Citrix reported no user names")


def _phases(ctx: Context, records: Iterable[dict[str, Any]]) -> None:
    slowest: dict[str, float | None] = {}
    for phase, check in PHASE_CHECKS.items():
        values = [ms for r in records if (ms := _number(r["phases"].get(phase))) is not None]
        slowest[phase] = percentile(values, 0.95)
        if values:
            figures = {"count": len(values), "p50_ms": percentile(values, 0.5), "p95_ms": slowest[phase]}
            ctx.observe(check, ALL_LOGONS, figures)
        else:
            ctx.failed(check, ALL_LOGONS, "Citrix reported no times for this phase")
    ctx.observe("LOG-09", ALL_LOGONS, slowest)


# Session hosts -------------------------------------------------------------


def collect_hosts(ctx: Context) -> None:
    ids = [c.id for c in HOSTS]
    if not ctx.site.get("sampled_hosts"):
        ctx.na(ids, "Session hosts", "No session hosts to sample are set for this site")
        return
    ctx.progress("Sampling session hosts")
    for host, parts in read_hosts(ctx).items():
        if isinstance(parts, RemoteError):
            ctx.failed(ids, host, parts)
            continue
        ctx.record("host_sample", host_record(host, parts))
        disk = parts["disk"].get("value")
        if disk is None:
            ctx.failed(("HST-01", "HST-08"), host, parts["disk"]["error"])
        else:
            ctx.observe("HST-01", host, {"read_ms": disk["read_ms"], "write_ms": disk["write_ms"]})
            ctx.observe("HST-08", host, disk["queue"])
        for check, name in (("HST-06", "cpu"), ("HST-07", "memory")) + tuple(
            (check, name) for name, check in PROCESS_CHECKS.items()
        ):
            if "error" in parts[name]:
                ctx.failed(check, host, parts[name]["error"])
            else:
                ctx.observe(check, host, parts[name]["value"])


PACKS = (
    Pack(
        "network",
        "Network",
        "Session round trip, network latency, failed connections, and timed connections and pings, over the last 24 hours.",
        tuple(c.id for c in NETWORK),
        collect_network,
        collect_cloud=collect_network,
    ),
    Pack(
        "logons",
        "Logons",
        "How long logons took over the last 24 hours, which phase was slowest and for whom.",
        tuple(c.id for c in LOGONS),
        collect_logons,
        collect_cloud=collect_logons,
    ),
    Pack(
        "hosts",
        "Session hosts",
        "A short sample of disk, processor, memory and key processes on the chosen session hosts.",
        tuple(c.id for c in HOSTS),
        collect_hosts,
    ),
)
