"""Judges and collectors of the network, logon and session host packs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app import trends
from app.models import RemoteError
from app.packs import monitor, monitor_sources
from app.packs.monitor import CHECKS, PACKS, collect_once, phase_ms

KNOWN = {c.id: c for c in CHECKS}
NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
AT = (datetime.now(UTC) - timedelta(hours=2)).isoformat()


def judge(check, value, **limits):
    return KNOWN[check].judge(value, {**KNOWN[check].thresholds, **limits})


def status(sink, check, entity):
    found = [o for o in sink.observations if (o.check, o.entity) == (check, entity)]
    assert len(found) == 1, f"{check} {entity}: {len(found)}"
    if found[0].read != "ok":
        return "unknown" if found[0].read == "failed" else "not_applicable"
    return judge(check, found[0].value).status


def value(sink, check, entity):
    return next(o.value for o in sink.observations if (o.check, o.entity) == (check, entity))


def test_every_id_is_present_once_with_the_right_kinds():
    ids = [f"NET-{n:02}" for n in range(1, 11)] + [f"LOG-{n:02}" for n in range(1, 12)]
    assert [c.id for c in CHECKS] == ids + [f"HST-{n:02}" for n in range(1, 9)]
    assert all(c.kinds == {"onprem", "cloud"} and not c.needs_pvs and c.value_doc for c in CHECKS)
    assert [p.id for p in PACKS] == ["network", "logons", "hosts"]
    assert sorted(i for p in PACKS for i in p.checks) == sorted(KNOWN)
    assert [p.collect_cloud is not None for p in PACKS] == [True, True, False]


def test_every_limit_can_be_changed_on_a_site():
    assert set(trends.LIMITS) == {name for c in CHECKS for name in c.thresholds}


CAUSES = {"network": 1, "host": 2, "mixed": 0, "unknown": 0}
LOGON = {"count": 4, "p50_ms": 9000, "p95_ms": 30000, "p99_ms": 31000, "slow": 0}


@pytest.mark.parametrize(
    ("check", "given", "expected"),
    [
        ("NET-01", 149, "ok"),
        ("NET-01", 150, "warning"),
        ("NET-01", {"p50": 1, "p95": 149, "p99": 900, "sessions": 9, "listed": 9}, "ok"),
        ("NET-01", {"p50": 1, "p95": 150, "p99": 900, "sessions": 900, "listed": 200}, "warning"),
        ("NET-02", 10, "ok"),
        ("NET-02", 39.9, "ok"),
        ("NET-02", 40, "warning"),
        ("NET-02", 0, "unknown"),
        ("NET-02", 64000, "unknown"),
        ("NET-02", {"p50": 1, "p95": 79, "count": 3, "unusable": 1}, "ok"),
        ("NET-02", {"p50": 1, "p95": 80, "count": 3, "unusable": 0}, "warning"),
        ("NET-03", {"rtt_ms": 100, "latency_ms": None}, "ok"),
        ("NET-03", {"rtt_ms": 200, "latency_ms": None}, "unknown"),
        ("NET-03", {"rtt_ms": 200, "latency_ms": 0}, "unknown"),
        ("NET-03", {"rtt_ms": 200, "latency_ms": 60}, "warning"),
        ("NET-03", {"rtt_ms": 200, "latency_ms": 5}, "warning"),
        ("NET-03", {"rtt_ms": 200, "latency_ms": 20}, "warning"),
        ("NET-03", {"slow": 3} | CAUSES, "info"),
        ("NET-04", {"count": 1, "p50": 1, "p95": 1}, "info"),
        ("NET-05", {"count": 1, "p50": 1, "p95": 1}, "info"),
        ("NET-06", {"p50_ms": 1, "p95_ms": 2}, "info"),
        ("NET-06", {"p50_ms": None, "p95_ms": None}, "unknown"),
        ("NET-07", {"attempts": 10, "failures": 0}, "ok"),
        ("NET-07", {"attempts": 10, "failures": 1}, "warning"),
        ("NET-07", {"attempts": 10, "failures": 10}, "error"),
        ("NET-07", {"attempts": 10, "failures": 10, "ping": True}, "unknown"),
        ("NET-07", {"attempts": 10, "failures": 1, "ping": True}, "warning"),
        ("NET-07", {"attempts": 0, "failures": 0}, "unknown"),
        ("NET-08", 0, "info"),
        ("NET-08", 4, "info"),
        ("NET-09", {"collected": 8, "expected": 10}, "ok"),
        ("NET-09", {"collected": 7, "expected": 10}, "unknown"),
        ("NET-09", {"collected": 0, "expected": 0}, "unknown"),
        ("NET-10", 5, "info"),
        ("LOG-01", LOGON, "ok"),
        ("LOG-01", LOGON | {"p95_ms": 30001}, "warning"),
        ("LOG-02", LOGON, "info"),
        ("LOG-09", {"gpo": 5000, "hdx": None}, "info"),
        ("LOG-09", {"gpo": None, "hdx": None}, "unknown"),
        ("LOG-10", LOGON, "ok"),
        ("LOG-10", LOGON | {"p95_ms": 40000}, "warning"),
        ("LOG-10", {"count": 0, "p50_ms": None, "p95_ms": None, "slow": 0}, "info"),
        ("LOG-11", LOGON, "info"),
        ("HST-01", {"read_ms": 15, "write_ms": None}, "ok"),
        ("HST-01", {"read_ms": 1, "write_ms": 15.1}, "error"),
        ("HST-01", {"read_ms": None, "write_ms": None}, "info"),
        ("HST-02", {"count": 0, "cpu_percent": 0, "memory_mb": 0}, "info"),
        ("HST-05", {"count": 1, "cpu_percent": 50, "memory_mb": 9}, "info"),
        ("HST-06", 90, "info"),
        ("HST-07", 90, "info"),
        ("HST-08", 0, "info"),
    ],
)
def test_judges(check, given, expected):
    assert judge(check, given).status == expected


def test_verdicts_say_what_was_found():
    assert "network" in judge("NET-03", {"rtt_ms": 200, "latency_ms": 60}).text
    assert "session host" in judge("NET-03", {"rtt_ms": 200, "latency_ms": 5}).text
    slowest = judge("LOG-09", {"gpo": 5000, "hdx": None, "profile_load": 9000}).text
    assert "9.0 s" in slowest and "Not reported: " in slowest
    assert judge("NET-07", {"attempts": 10, "failures": 1}).text == "1 of 10 connections failed (10%)"
    assert judge("NET-01", 200, rtt_slow_ms=250).status == "ok"


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        ("2026-12-23T10:00:00Z", "2026-12-23T10:00:12.5Z", 12500),
        ("2026-12-23T10:00:00Z", "2026-12-23T10:00:00Z", 0),
        ("2026-12-23T10:00:00Z", None, None),
        (None, "2026-12-23T10:00:00Z", None),
        ("2026-12-23T10:00:01Z", "2026-12-23T10:00:00Z", None),
        ("rubbish", "2026-12-23T10:00:00Z", None),
    ],
)
def test_phase_ms(start, end, expected):
    assert phase_ms(start, end) == expected


# Collectors ------------------------------------------------------------------


def who(user="jdoe", machine="CORP\\VDA1", address="10.1.2.3"):
    return {
        "User": user and {"UserName": user},
        "Machine": machine and {"Name": machine, "DesktopGroup": {"Name": "Clinical"}},
        "CurrentConnection": {"ClientAddress": address},
    }


def metric(key="s1", rtt=200, latency=60, at=AT, **kw):
    session = {"SessionKey": key} | who(**kw)
    return {"Id": 1, "CollectedDate": at, "IcaRttMS": rtt, "IcaLatency": latency, "Session": session}


def logon(key=1, total=40000, start="2026-12-23T06:00:00Z", **kw):
    return {
        "Id": key,
        "LogOnStartDate": start,
        "LogOnEndDate": "2026-12-23T06:00:40Z",
        "BrokeringDuration": 900,
        "GpoStartDate": "2026-12-23T06:00:01Z",
        "GpoEndDate": "2026-12-23T06:00:13.500Z",
        "ProfileLoadStartDate": None,
        "ProfileLoadEndDate": None,
        "ClientAddress": "10.9.9.9",
        "Session": {"SessionKey": f"s{key}", "LogOnDuration": total} | who(**kw),
    }


@pytest.fixture
def farm(monkeypatch):
    """answers[entity set] = rows or a RemoteError. farm.paths holds every request."""

    class Farm(dict):
        paths: list[str] = []

        def get(self, path):
            self.paths.append(path)
            answer = self[path.split("?")[0]] if path.split("?")[0] in self else []
            if callable(answer):
                answer = answer(path)
            if isinstance(answer, Exception):
                raise answer
            yield from answer

    fake = Farm()
    fake.paths = []
    monkeypatch.setattr(monitor_sources, "ODataClient", lambda *a, **k: fake)
    return fake


def network(ctx):
    monitor.collect_network(ctx)


def test_network_normal(farm, fake_context):
    farm["SessionMetrics"] = [
        metric(rtt=300, latency=60),
        metric(rtt=200, latency=0),
        metric("s2", rtt=50, latency=64000, user=None, machine=None, address="10.1.9.9"),
        metric("s3", rtt=0, latency=5),
    ]
    farm["ConnectionFailureLogs"] = [
        {"Id": 5, "FailureDate": AT, "ConnectionFailureEnumValue": 3},
        {"Id": 6, "FailureDate": AT, "ConnectionFailureEnumValue": 3},
        {"Id": 7, "FailureDate": AT, "ConnectionFailureEnumValue": 999},
    ]
    ctx, sink = fake_context()
    network(ctx)
    assert value(sink, "NET-01", "VDA1|jdoe|s1") == 250
    assert value(sink, "NET-02", "VDA1|jdoe|s1") == 60, "an unusable reading is left out of the median"
    assert status(sink, "NET-02", "Unknown machine|Unknown user|s2") == "unknown"
    assert not [o for o in sink.observations if "s3" in o.entity], (
        "a session with no round trip is not listed"
    )
    assert value(sink, "NET-01", "All sessions")["sessions"] == 2
    assert value(sink, "NET-02", "All sessions") == {"count": 1, "p50": 120, "p95": 120, "unusable": 1}
    assert value(sink, "NET-03", "All sessions") == {
        "slow": 1,
        "network": 1,
        "host": 0,
        "mixed": 0,
        "unknown": 0,
    }
    assert value(sink, "NET-04", "10.1.2.0/24")["count"] == 2
    assert {o.entity for o in sink.observations if o.check == "NET-05"} == {
        "Machine VDA1",
        "Delivery group Clinical",
    }
    assert value(sink, "NET-08", "Registration timed out") == 2
    assert value(sink, "NET-08", "Code 999") == 1
    assert value(sink, "NET-09", "This run") == {"collected": 3, "expected": 3}
    assert status(sink, "NET-06", "Probes") == "not_applicable"
    assert status(sink, "NET-10", "NetScaler") == "not_applicable"
    assert len(sink.records["session_latency"]) == 4 and len(sink.records["failure"]) == 3


def test_network_empty_farm(farm, fake_context):
    ctx, sink = fake_context()
    network(ctx)
    for check in ("NET-01", "NET-02", "NET-03", "NET-04", "NET-05"):
        assert status(sink, check, "All sessions") == "not_applicable"
    assert value(sink, "NET-08", "All connections") == 0
    assert status(sink, "NET-09", "This run") == "ok"


@pytest.mark.parametrize("rtt", [None, 0])
def test_readings_without_a_round_trip_time_are_unknown(farm, fake_context, rtt):
    farm["SessionMetrics"] = [metric(rtt=rtt), metric("s2", rtt=rtt)]
    ctx, sink = fake_context()
    network(ctx)
    for check in ("NET-01", "NET-02", "NET-03", "NET-04", "NET-05"):
        found = next(o for o in sink.observations if o.check == check)
        assert (found.entity, found.read) == ("All sessions", "failed")
        assert "2 session readings" in found.reason


def test_network_unreachable_monitor_leaves_nothing_out(farm, fake_context):
    for name in ("SessionMetrics", "ConnectionFailureLogs", "Connections"):
        farm[name] = RemoteError("unreachable", "No answer from ddc1")
    ctx, sink = fake_context()
    network(ctx)
    assert {o.check for o in sink.observations} == {f"NET-{n:02}" for n in range(1, 11)}
    assert status(sink, "NET-01", "All sessions") == status(sink, "NET-08", "All connections") == "unknown"
    assert status(sink, "NET-09", "This run") == "unknown"
    reason = next(o.reason for o in sink.observations if o.check == "NET-01")
    assert reason == "No answer from ddc1"


def test_missing_fields_are_unknown_not_zero(farm, fake_context):
    farm["SessionMetrics"] = [metric(latency=None, address=None, machine=None)]
    ctx, sink = fake_context()
    network(ctx)
    for check in ("NET-02", "NET-04"):
        assert status(sink, check, "All sessions") == "unknown"
    assert status(sink, "NET-02", "Unknown machine|jdoe|s1") == "unknown"
    assert status(sink, "NET-03", "Unknown machine|jdoe|s1") == "unknown"
    assert status(sink, "NET-05", "All sessions") == "unknown"


def test_only_the_slowest_sessions_are_listed(farm, fake_context):
    farm["SessionMetrics"] = [metric(f"s{n}", rtt=n + 1) for n in range(250)]
    ctx, sink = fake_context()
    network(ctx)
    listed = [o for o in sink.observations if o.check == "NET-01" and o.entity != "All sessions"]
    assert len(listed) == 200 and min(o.value for o in listed) == 51
    assert value(sink, "NET-01", "All sessions") | {"p50": 0, "p95": 0, "p99": 0} == {
        "p50": 0,
        "p95": 0,
        "p99": 0,
        "sessions": 250,
        "listed": 200,
    }


def test_older_monitor_that_refuses_the_field_list(farm, fake_context):
    old = metric()
    del old["IcaLatency"]
    farm["SessionMetrics"] = lambda path: (
        RemoteError("protocol", "Citrix Monitor answered with HTTP 400")
        if "$select=Id,CollectedDate" in path
        else [old]
    )
    ctx, sink = fake_context()
    network(ctx)
    assert status(sink, "NET-01", "VDA1|jdoe|s1") == "warning"
    assert status(sink, "NET-02", "All sessions") == "unknown"


def test_probe_from_the_app_server(farm, fake_context, monkeypatch):
    def probe(host, _port, **_kw):
        if host == "gone":
            raise RemoteError("unreachable", "The name gone could not be found")
        return [1.0, 3.0, None, 2.0]

    monkeypatch.setattr(monitor_sources.tcp, "probe", probe)
    ctx, sink = fake_context(tcp_targets=[{"host": "sf1", "port": 443}, {"host": "gone", "port": 1}])
    network(ctx)
    assert value(sink, "NET-07", "App server to sf1:443") == {"attempts": 4, "failures": 1}
    assert value(sink, "NET-06", "App server to sf1:443")["p50_ms"] == 2.0
    assert status(sink, "NET-07", "App server to gone:1") == "unknown"
    assert len(sink.records["probe"]) == 1


def test_ping_from_the_app_server_and_from_chosen_servers(farm, fake_context, monkeypatch):
    monkeypatch.setattr(monitor_sources, "ping_times", lambda _host, attempts: [4.0, None] * (attempts // 2))
    ctx, sink = fake_context(ping_targets=["gw"])
    network(ctx)
    assert value(sink, "NET-07", "App server to gw (ping)") == {"attempts": 10, "failures": 5, "ping": True}
    assert value(sink, "NET-06", "App server to gw (ping)")["p50_ms"] == 4.0
    rows = [{"key": "gw (ping)", "value": {"times": [None] * 10}}]
    ctx, sink = fake_context({("pc1", "tcp_probe"): rows}, ping_targets=["gw"], probe_sources=["pc1"])
    network(ctx)
    assert status(sink, "NET-07", "pc1 to gw (ping)") == "unknown"
    assert ctx.ps.calls[0][2]["targets"] == [{"key": "gw (ping)", "host": "gw", "port": None}]


def test_probe_from_chosen_servers(farm, fake_context):
    rows = [{"key": "sf1:443", "value": {"times": [None] * 10}}, {"key": "sf2:443", "error": "No such name"}]
    ctx, sink = fake_context(
        {("srv1", "tcp_probe"): rows},
        tcp_targets=[{"host": "sf1", "port": 443}, {"host": "sf2", "port": 443}],
        probe_sources=["srv1", "srv2"],
    )
    network(ctx)
    assert status(sink, "NET-07", "srv1 to sf1:443") == "error"
    assert status(sink, "NET-06", "srv1 to sf1:443") == "unknown"
    assert status(sink, "NET-07", "srv1 to sf2:443") == "unknown"
    assert status(sink, "NET-07", "srv2 to sf1:443") == status(sink, "NET-06", "srv2 to sf2:443") == "unknown"
    assert ctx.ps.calls[0][2]["attempts"] == 10 and ctx.ps.calls[0][2]["timeout_ms"] == 2000


def test_logons_normal(farm, fake_context):
    farm["Connections"] = [
        logon(1, 40000),
        logon(2, 10000, start="2026-12-23T12:00:00Z", user="asmith"),
        logon(3, None),
    ]
    ctx, sink = fake_context(shift_windows=["06:30-07:30", "23:00-01:00"], timezone="Europe/Paris")
    monitor.collect_logons(ctx)
    everyone = value(sink, "LOG-01", "All logons")
    assert (everyone["count"], everyone["slow"]) == (2, 1)
    assert status(sink, "LOG-01", "All logons") == "warning"
    assert value(sink, "LOG-05", "All logons")["p95_ms"] == 12500
    assert value(sink, "LOG-02", "All logons")["p50_ms"] == 900
    assert status(sink, "LOG-06", "All logons") == "unknown"
    phases = value(sink, "LOG-09", "All logons")
    assert phases["gpo"] == 12500 and phases["profile_load"] is None and len(phases) == 7
    assert value(sink, "LOG-10", "06:30-07:30")["count"] == 1, "06:00 UTC is 07:00 in Paris"
    assert status(sink, "LOG-10", "23:00-01:00") == "info"
    assert [o.entity for o in sink.observations if o.check == "LOG-11"] == ["jdoe", "asmith"]
    assert sink.records["logon"][0]["client_address"] == "10.9.9.9"
    assert "IsReconnect eq false" in farm.paths[0]


def test_logons_window_over_midnight():
    inside = monitor._in_window
    clock = datetime.fromisoformat
    assert inside(clock("2026-01-01T23:30").time(), "23:00-01:00")
    assert inside(clock("2026-01-01T00:59").time(), "23:00-01:00")
    assert not inside(clock("2026-01-01T01:00").time(), "23:00-01:00")


@pytest.mark.parametrize(
    ("answer", "expected"),
    [([], "not_applicable"), (RemoteError("unreachable", "No answer"), "unknown")],
)
def test_logons_empty_and_unreachable(farm, fake_context, answer, expected):
    farm["Connections"] = answer
    ctx, sink = fake_context()
    monitor.collect_logons(ctx)
    assert [o.check for o in sink.observations] == [f"LOG-{n:02}" for n in range(1, 12)]
    assert {status(sink, o.check, "All logons") for o in sink.observations} == {expected}


def test_logons_without_durations_or_names(farm, fake_context):
    farm["Connections"] = [logon(1, None)]
    ctx, sink = fake_context()
    monitor.collect_logons(ctx)
    for check in ("LOG-01", "LOG-10", "LOG-11"):
        assert status(sink, check, "All logons") == "unknown"
    assert status(sink, "LOG-05", "All logons") == "info"


def host_rows(**changes):
    use = {"count": 2, "cpu_raw": 400, "memory_mb": 100}
    parts = {
        "processors": 8,
        "disk": {"read_ms": 20, "write_ms": None, "reads": 5, "writes": 0, "queue": 0.5},
        "cpu": 40,
        "memory": 60,
    } | {f"group:{g}": use for g in monitor_sources.GROUPS}
    parts |= changes
    return [
        {"key": k, "error": v.args[0]} if isinstance(v, Exception) else {"key": k, "value": v}
        for k, v in parts.items()
    ]


def test_hosts_normal_and_unreachable(fake_context):
    ctx, sink = fake_context({("vda1", "host_sample"): host_rows()}, sampled_hosts=["vda1", "vda2"])
    monitor.collect_hosts(ctx)
    assert value(sink, "HST-02", "vda1") == {"count": 2, "cpu_percent": 50, "memory_mb": 100}
    assert status(sink, "HST-01", "vda1") == "error"
    assert {status(sink, f"HST-{n:02}", "vda2") for n in range(1, 9)} == {"unknown"}
    assert len(sink.observations) == 16
    metrics = sink.records["host_sample"][0]["metrics"]
    assert set(metrics) == set(monitor.HOST_METRICS)
    assert metrics["security_cpu"] == 50 and metrics["disk_write_ms"] is None
    epic = next(g for g in ctx.ps.calls[0][2]["groups"] if g["name"] == "epic")
    assert "Hyperspace" in epic["prefixes"]


def test_host_field_errors(fake_context):
    denied = ValueError("Access is denied")
    rows = host_rows(disk=denied, processors=denied)
    ctx, sink = fake_context({"host_sample": rows}, sampled_hosts=["vda1"])
    monitor.collect_hosts(ctx)
    found = {check: status(sink, check, "vda1") for check in (f"HST-{n:02}" for n in range(1, 9))}
    assert found == {f"HST-{n:02}": "info" if n in (6, 7) else "unknown" for n in range(1, 9)}
    assert next(o.reason for o in sink.observations if o.check == "HST-01") == "Access is denied"


def test_no_hosts_set(fake_context):
    ctx, sink = fake_context()
    monitor.collect_hosts(ctx)
    assert {status(sink, f"HST-{n:02}", "Session hosts") for n in range(1, 9)} == {"not_applicable"}


# collect_once ------------------------------------------------------------------


def since(hours):
    return dict.fromkeys(("latency", "logons", "failures", "hosts", "probes"), NOW - timedelta(hours=hours))


def test_collect_once_reports_each_source_by_itself(farm, fake_context):
    farm["SessionMetrics"] = [metric()]
    farm["Connections"] = RemoteError("denied", "The account may not read this")
    ctx, sink = fake_context({"host_sample": host_rows()}, sampled_hosts=["vda1"])
    assert collect_once(ctx, since(1), NOW) == {
        "latency": None,
        "logons": "The account may not read this",
        "failures": None,
        "hosts": None,
        "probes": None,
    }
    assert len(sink.records["session_latency"]) == len(sink.records["host_sample"]) == 1
    assert "2026-12-23T11:00:00.000Z" in farm.paths[0] and "2026-12-23T12:00:00.000Z" in farm.paths[0]
    assert not [p for p in farm.paths if p.startswith("ResourceUtilizationSummary")]


def test_first_collection_fills_in_machine_averages(farm, fake_context):
    farm["ResourceUtilizationSummary"] = [
        {"SummaryDate": "2026-12-10T10:00:00Z", "AvgIcaRttInMs": 80, "Machine": who()["Machine"]},
        {"SummaryDate": "2026-12-10T11:00:00Z", "AvgIcaRttInMs": None, "Machine": who()["Machine"]},
    ]
    ctx, sink = fake_context()
    assert collect_once(ctx, since(25), NOW)["latency"] is None
    (record,) = sink.records["session_latency"]
    assert (record["source"], record["session_key"], record["rtt_ms"]) == (
        "machine_average",
        "machine:VDA1",
        80,
    )
    assert record["latency_ms"] is None
    history = next(p for p in farm.paths if p.startswith("Resource"))
    assert "2026-11-23T12:00:00.000Z" in history and "2026-12-22T11:00:00.000Z" in history


def test_missing_machine_averages_do_not_fail_the_collection(farm, fake_context):
    farm["ResourceUtilizationSummary"] = RemoteError("protocol", "Citrix Monitor answered with HTTP 404")
    ctx, _sink = fake_context()
    assert collect_once(ctx, since(25), NOW)["latency"] is None


def test_hosts_fail_only_when_none_answers(farm, fake_context):
    ctx, _ = fake_context({("vda1", "host_sample"): host_rows()}, sampled_hosts=["vda1", "vda2"])
    assert collect_once(ctx, since(1), NOW)["hosts"] is None
    ctx, _ = fake_context(sampled_hosts=["vda1", "vda2"])
    assert "remote management" in collect_once(ctx, since(1), NOW)["hosts"]


def test_collect_once_without_an_account(fake_context):
    ctx, _ = fake_context()
    ctx.windows = None
    outcome = collect_once(ctx, since(1), NOW)
    assert "Windows account" in outcome["latency"] and outcome["probes"] is None


def test_cloud_reader_uses_the_cloud_client(fake_context, monkeypatch):
    import sys
    import types

    paths = []

    class CloudClient:
        def __init__(self, site, credential, *, check_cancelled):
            assert site.kind == "cloud" and credential.client_id == "client"
            check_cancelled()

        def get(self, path):
            paths.append(path)
            return iter([])

    monkeypatch.setitem(sys.modules, "app.connect.cloud", types.SimpleNamespace(CloudClient=CloudClient))
    ctx, sink = fake_context(kind="cloud")
    monitor.collect_logons(ctx)
    assert paths[0].startswith("/monitorodata/Connections?$filter=")
    assert {o.read for o in sink.observations} == {"not_applicable"}


def test_records_can_be_stored_and_summarised(farm, fake_context, database_url):
    """The keys sent here are the ones app.trends stores."""
    from psycopg.types.json import Jsonb

    from app.db import Database, migrate

    migrate(database_url, None, None)
    database = Database(database_url)
    farm["SessionMetrics"] = [metric()]
    farm["Connections"] = [logon()]
    farm["ConnectionFailureLogs"] = [{"Id": 5, "FailureDate": AT, "ConnectionFailureEnumValue": 3}]
    ctx, sink = fake_context({"host_sample": host_rows()}, sampled_hosts=["vda1"])
    collect_once(ctx, since(1), NOW)
    sink.records["probe"].append(monitor_sources._probe("App server", "a:1", [1.0, None]))
    with database.connection() as conn:
        conn.execute(
            "INSERT INTO sites (id, name, kind, config) OVERRIDING SYSTEM VALUE VALUES (1, 'x', 'onprem', %s)",
            (Jsonb({}),),
        )
        for kind, records in sink.records.items():
            for record in records:
                trends.store(conn, ctx.site, kind, [record], b"k" * 32)
        for table in ("session_latency", "logons", "failures", "host_samples", "probes"):
            assert conn.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"] == 1, table
    database.close()
