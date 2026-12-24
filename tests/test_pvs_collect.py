"""The PVS collectors against made-up script answers. Nothing here contacts a server."""

from __future__ import annotations

import pytest

from app.models import RemoteError
from app.packs import server_facts
from app.packs.pvs import CHECKS, PACKS
from app.packs.pvs_farm import FARM, collect_farm, collect_vdisks
from app.packs.pvs_servers import FARM_SIDE, HOST_CHECKS, SERVER_CHECKS, collect_servers
from app.packs.pvs_targets import ALL_CHECKS, collect_targets, parse_status
from app.packs.pvs_targets import HOST_CHECKS as TARGET_HOST_CHECKS

BY_ID = {c.id: c for c in CHECKS}
GB = 1024**3
FARM_ROWS = [
    {"key": "snapin", "value": True},
    {"key": "FarmName", "value": "Farm1"},
    {"key": "DatabaseServerName", "value": "sql1"},
    {"key": "DatabaseName", "value": "pvsdb"},
    {"key": "OfflineDatabaseSupportEnabled", "value": False},
    {"key": "LicenseServer", "value": ""},
]
UNREACHABLE = RemoteError("unreachable", "No connection")
NO_SNAPIN = RemoteError("missing_tool", "The snap-in is not installed")


def farm(farm_rows=None, **parts):
    """Answers the pvs_farm script by the part it is asked for."""

    def answer(_host, params):
        rows = {"farm": FARM_ROWS if farm_rows is None else farm_rows, **parts}[params["read"]]
        if isinstance(rows, Exception):
            raise rows
        return rows

    return answer


def got(sink, check, entity):
    found = [o for o in sink.observations if (o.check, o.entity) == (check, entity)]
    assert len(found) == 1, f"{check} {entity}: {len(found)} observations"
    return found[0]


def status(sink, check, entity, **limits):
    one = got(sink, check, entity)
    if one.read != "ok":
        return "unknown" if one.read == "failed" else "not_applicable"
    return BY_ID[check].judge(one.value, {**BY_ID[check].thresholds, **limits}).status


def entities(sink, check):
    return sorted(o.entity for o in sink.observations if o.check == check)


def assert_unique(sink):
    keys = [(o.check, o.entity) for o in sink.observations]
    assert len(keys) == len(set(keys))


@pytest.fixture(autouse=True)
def quiet_ping(monkeypatch):
    monkeypatch.setattr(server_facts, "ping", lambda host: "Success")


# Every pack ------------------------------------------------------------------
@pytest.mark.parametrize("pack", PACKS, ids=lambda p: p.id)
def test_no_pvs_servers_is_not_applicable_and_contacts_nothing(fake_context, pack):
    ctx, sink = fake_context()
    pack.collect(ctx)
    assert {o.check for o in sink.observations} == set(pack.checks)
    assert {o.read for o in sink.observations} == {"not_applicable"}
    assert ctx.ps.calls == []


@pytest.mark.parametrize("pack", PACKS, ids=lambda p: p.id)
def test_unreachable_server_fails_every_check_with_the_reason(fake_context, pack):
    ctx, sink = fake_context({"pvs_farm": UNREACHABLE, "server_facts": UNREACHABLE}, pvs_servers=["pvs1"])
    pack.collect(ctx)
    failed = [o for o in sink.observations if o.check != "PVS-02"]
    assert {o.check for o in failed} == set(pack.checks) - {"PVS-02"}
    assert all(o.read == "failed" and "No connection" in o.reason for o in failed)
    assert_unique(sink)


# Farm ------------------------------------------------------------------------
def test_farm_is_read(fake_context):
    ctx, sink = fake_context({"pvs_farm": farm()}, pvs_servers=["pvs1"])
    collect_farm(ctx)
    assert got(sink, "PVF-01", FARM).value == "Farm1"
    assert got(sink, "PVF-04", FARM).value is False
    assert got(sink, "PVF-05", FARM).value == ""
    assert status(sink, "OUT-03", FARM) == "ok"


def test_one_farm_field_that_errors_leaves_the_others(fake_context):
    rows = [
        r if r["key"] != "DatabaseName" else {"key": "DatabaseName", "error": "Denied"} for r in FARM_ROWS
    ]
    ctx, sink = fake_context({"pvs_farm": farm(rows[:-1])}, pvs_servers=["pvs1"])
    collect_farm(ctx)
    assert got(sink, "PVF-03", FARM).reason == "Denied"
    assert got(sink, "PVF-05", FARM).read == "failed"  # the row is absent
    assert got(sink, "PVF-01", FARM).read == "ok"


def test_second_server_is_used_when_the_first_has_no_snapin(fake_context):
    answers = {("pvs1", "pvs_farm"): NO_SNAPIN, ("pvs2", "pvs_farm"): farm()}
    ctx, sink = fake_context(answers, pvs_servers=["pvs1", "pvs2"])
    collect_farm(ctx)
    assert got(sink, "PVF-01", FARM).value == "Farm1"
    assert got(sink, "OUT-03", FARM).value == {"available_on": ["pvs2"], "missing_on": ["pvs1"]}


def test_missing_snapin_is_an_error_and_one_clear_reason(fake_context):
    ctx, sink = fake_context({"pvs_farm": NO_SNAPIN}, pvs_servers=["pvs1"])
    collect_farm(ctx)
    assert status(sink, "OUT-03", FARM) == "error"
    reasons = {o.reason for o in sink.observations if o.check != "OUT-03"}
    assert reasons == {"pvs1: The snap-in is not installed"}


def test_farm_that_does_not_answer_is_not_a_missing_snapin(fake_context):
    rows = [{"key": "snapin", "value": True}, {"key": "farm", "error": "SOAP is down"}]
    ctx, sink = fake_context({"pvs_farm": farm(rows)}, pvs_servers=["pvs1"])
    collect_farm(ctx)
    assert status(sink, "OUT-03", FARM) == "ok"
    assert "SOAP is down" in got(sink, "PVF-01", FARM).reason


def test_refused_password_is_not_tried_on_the_next_server(fake_context):
    ctx, _ = fake_context({"pvs_farm": RemoteError("auth", "Refused")}, pvs_servers=["pvs1", "pvs2"])
    collect_farm(ctx)
    assert [c[0] for c in ctx.ps.calls] == ["pvs1"]


# Servers ---------------------------------------------------------------------
FACT_ROWS = [
    {"key": "service:soapserver", "value": "Running"},
    {"key": "service:StreamService", "value": "Stopped"},
    {"key": "service:BNTFTP", "value": "Running"},
    {"key": "cpu", "value": 20.5},
    {"key": "memory_percent", "value": 60},
    {"row": "disk", "drive": "C:", "value": 40},
    {"row": "disk", "drive": "D:", "value": 4},
]


def server(name, active=1, devices=3):
    return {"row": "server", "name": name, "status": active, "device_count": devices}


def test_servers_are_read(fake_context):
    answers = {"pvs_farm": farm(servers=[server("PVS1")]), "server_facts": FACT_ROWS}
    ctx, sink = fake_context(answers, pvs_servers=["pvs1.corp.example"])
    collect_servers(ctx)
    name = "pvs1.corp.example"
    assert got(sink, "PVS-01", name).value == "PVS1"
    for check, wanted in {"PVS-02": "ok", "PVS-03": "ok", "PVS-04": "error", "PVS-06": "ok"}.items():
        assert status(sink, check, name) == wanted
    assert (
        status(sink, "PVS-07", name) == status(sink, "PVS-09", name) == status(sink, "PVS-10", name) == "ok"
    )
    assert status(sink, "PVS-08", f"{name}|D:") == "error"
    assert {o.check for o in sink.observations} == set(SERVER_CHECKS)
    assert_unique(sink)


def test_server_that_fails_ping_stays_in_the_report(fake_context, monkeypatch):
    def no_reply(_host):
        raise RemoteError("timeout", "No reply")

    monkeypatch.setattr(server_facts, "ping", no_reply)
    answers = {"pvs_farm": farm(servers=[server("pvs1")]), "server_facts": FACT_ROWS}
    ctx, sink = fake_context(answers, pvs_servers=["pvs1"])
    collect_servers(ctx)
    assert status(sink, "PVS-02", "pvs1") == "unknown"
    assert status(sink, "PVS-03", "pvs1") == status(sink, "PVS-09", "pvs1") == "ok"


def test_memory_query_failure_is_a_failed_reading(fake_context):
    rows = [
        r if r.get("key") != "memory_percent" else {"key": "memory_percent", "error": "WMI"}
        for r in FACT_ROWS
    ]
    ctx, sink = fake_context(
        {"pvs_farm": farm(servers=[server("pvs1")]), "server_facts": rows}, pvs_servers=["pvs1"]
    )
    collect_servers(ctx)
    assert got(sink, "PVS-07", "pvs1").read == "failed"


def test_one_server_status_error_leaves_the_name(fake_context):
    rows = [{"row": "server", "name": "pvs1", "error": "No answer"}]
    ctx, sink = fake_context({"pvs_farm": farm(servers=rows)}, pvs_servers=["pvs1"])
    collect_servers(ctx)
    assert got(sink, "PVS-01", "pvs1").value == "pvs1"
    assert got(sink, "PVS-09", "pvs1").reason == got(sink, "PVS-10", "pvs1").reason == "No answer"


def test_farm_server_that_was_not_entered_is_listed_but_never_contacted(fake_context):
    answers = {"pvs_farm": farm(servers=[server("pvs1"), server("pvs2")]), "server_facts": FACT_ROWS}
    ctx, sink = fake_context(answers, pvs_servers=["pvs1"])
    collect_servers(ctx)
    assert {c[0] for c in ctx.ps.calls} == {"pvs1"}
    assert status(sink, "PVS-09", "pvs2") == "ok"
    for check in HOST_CHECKS:
        assert "site settings" in got(sink, check, "pvs2").reason


def test_no_servers_in_the_farm_still_reports_the_entered_one(fake_context):
    ctx, sink = fake_context({"pvs_farm": farm(servers=[]), "server_facts": FACT_ROWS}, pvs_servers=["pvs1"])
    collect_servers(ctx)
    for check in FARM_SIDE:
        assert "not in the PVS farm" in got(sink, check, "pvs1").reason
    assert status(sink, "PVS-03", "pvs1") == "ok"


def test_same_short_name_in_two_domains_is_not_guessed(fake_context):
    ctx, sink = fake_context(
        {"pvs_farm": farm(servers=[server("pvs1")])}, pvs_servers=["pvs1.a.example", "pvs1.b.example"]
    )
    collect_servers(ctx)
    assert entities(sink, "PVS-09") == ["pvs1", "pvs1.a.example", "pvs1.b.example"]
    assert_unique(sink)


# vDisks ----------------------------------------------------------------------
def version(number, good=True):
    return {"version": number, "file": f"W11.{number}.avhdx", "device_count": 2, "created": "x", "good": good}


def disk(store="Store1", **changes):
    base = {"row": "vdisk", "name": "W11", "site": "S1", "store": store, "write_cache_type": 9}
    return {**base, "subnet_affinity": 1, "server": "", "versions": [version(0)], **changes}


def vdisks(fake_context, rows):
    ctx, sink = fake_context({"pvs_farm": farm(vdisks=rows)}, pvs_servers=["pvs1"])
    collect_vdisks(ctx)
    assert_unique(sink)
    return sink


def test_same_vdisk_name_in_two_stores_gives_two_rows(fake_context):
    sink = vdisks(fake_context, [disk(), disk("Store2", write_cache_type=0)])
    assert entities(sink, "PVD-01") == ["S1|Store1|W11", "S1|Store2|W11"]
    assert status(sink, "PVD-08", "S1|Store1|W11") == "ok"
    assert status(sink, "PVD-08", "S1|Store2|W11") == "error"
    assert got(sink, "PVD-04", "S1|Store1|W11|0").value == "W11.0.avhdx"
    assert got(sink, "PVD-05", "S1|Store1|W11|0").value == 2


def test_first_of_three_versions_bad_is_an_error(fake_context):
    sink = vdisks(fake_context, [disk(versions=[version(0, False), version(1), version(2)])])
    assert status(sink, "PVD-07", "S1|Store1|W11") == "error"
    assert len(entities(sink, "PVD-06")) == 3


@pytest.mark.parametrize(
    ("server_name", "nine", "ten"),
    [("", "ok", "ok"), ("pvs2", "not_applicable", "error"), (None, "unknown", "unknown")],
)
def test_fixed_server_and_load_balancing(fake_context, server_name, nine, ten):
    sink = vdisks(fake_context, [disk(server=server_name)])
    assert status(sink, "PVD-09", "S1|Store1|W11") == nine
    assert status(sink, "PVD-10", "S1|Store1|W11") == ten


def test_versions_that_error_leave_the_rest_of_the_vdisk(fake_context):
    row = disk(versions_error="Denied")
    del row["versions"]
    sink = vdisks(fake_context, [row])
    for check in ("PVD-04", "PVD-05", "PVD-06", "PVD-07"):
        assert got(sink, check, "S1|Store1|W11").reason == "Denied"
    assert status(sink, "PVD-08", "S1|Store1|W11") == "ok"


def test_one_site_that_errors_leaves_the_other_sites(fake_context):
    sink = vdisks(fake_context, [disk(), {"row": "site_error", "site": "S2", "error": "Denied"}])
    assert got(sink, "PVD-01", "Site S2").reason == "Denied"
    assert status(sink, "PVD-07", "S1|Store1|W11") == "ok"


def test_farm_without_vdisks_is_not_applicable(fake_context):
    sink = vdisks(fake_context, [])
    assert {o.read for o in sink.observations} == {"not_applicable"}
    assert len(sink.observations) == 10


# Target devices --------------------------------------------------------------
TYPE_ROW = {"row": "disk_type", "id": "id1", "type": 9}


def device(name="T1", **changes):
    base = {"row": "device", "name": name, "mac": f"mac-{name}", "domain": "corp.example", "site": "S1"}
    base |= {"collection": "Desktops", "template": False, "active": True, "status": "3,45"}
    base |= {"disk_file": "W11.vhdx", "disk_version": 2, "disk_id": "id1", "server": "pvs1"}
    return {**base, **changes}


def target(in_use=9, **errors):
    values = {
        "boot_seconds": 31,
        "software_version": "7.41",
        "wmi_vdisk": "W11.vhdx",
        "cache_volume_bytes": 20 * GB,
        "personality": True,
        "cache_type": in_use,
        "disk_name": "W11.vhdx",
        "disk_cache_bytes": 6 * GB,
        "overflow_bytes": 9 * GB,
        "nonpaged_bytes": GB,
    }
    return [
        {"key": k, "error": errors[k]} if k in errors else {"key": k, "value": v} for k, v in values.items()
    ]


def pings(_host, params):
    return [{"key": name, "value": "Success"} for name in params["names"]]


def targets(fake_context, devices, answers=None, thresholds=None, types=(TYPE_ROW,), **config):
    base = {"pvs_farm": farm(devices=[*types, *devices]), "pvs_ping": pings, "pvs_target": target()}
    ctx, sink = fake_context(
        {**base, **(answers or {})}, thresholds=thresholds, pvs_servers=["pvs1"], **config
    )
    collect_targets(ctx)
    assert_unique(sink)
    assert {o.check for o in sink.observations} == set(ALL_CHECKS)
    return ctx, sink


def test_target_is_read(fake_context):
    ctx, sink = targets(fake_context, [device()])
    values = {
        c: got(sink, c, "T1").value for c in ("PVT-04", "PVT-07", "PVT-08", "PVT-09", "PVT-10", "PVT-20")
    }
    assert values == {
        "PVT-04": 3,
        "PVT-07": "W11.vhdx",
        "PVT-08": 2,
        "PVT-09": "pvs1",
        "PVT-10": 31,
        "PVT-20": 9,
    }
    assert got(sink, "PVT-05", "T1").value == {"retries": 3, "ram_cache_percent": 45}
    assert status(sink, "PVT-03", "T1") == "ok"
    assert got(sink, "PVT-21", "S1|Desktops").value == {"included": True, "devices": 1}
    assert ("T1.corp.example", "pvs_target", {"drive": "D"}) in ctx.ps.calls


@pytest.mark.parametrize(
    ("cache_type", "applies"),
    [
        (4, {"PVT-15", "PVT-19"}),
        (9, {"PVT-16", "PVT-17", "PVT-19"}),
        (12, {"PVT-16", "PVT-17", "PVT-19"}),
        (3, {"PVT-18"}),
        (0, set()),
    ],
)
def test_only_the_checks_for_the_type_in_use_apply(fake_context, cache_type, applies):
    _, sink = targets(fake_context, [device()], {"pvs_target": target(cache_type)})
    checks = {f"PVT-{n}" for n in range(15, 20)}
    assert {c for c in checks if got(sink, c, "T1").read == "ok"} == applies
    assert {c for c in checks if got(sink, c, "T1").read == "not_applicable"} == checks - applies


def test_missing_cache_file_does_not_show_another_targets_size(fake_context):
    answers = {("T2.corp.example", "pvs_target"): target(overflow_bytes="File was not found")}
    _, sink = targets(fake_context, [device("T1"), device("T2")], answers)
    assert status(sink, "PVT-16", "T1") == "error"
    assert got(sink, "PVT-16", "T2").value is None
    assert got(sink, "PVT-16", "T2").reason == "File was not found"


def test_unread_cache_type_makes_its_checks_unknown(fake_context):
    _, sink = targets(
        fake_context, [device()], {"pvs_target": target(cache_type="No file", personality="No file")}
    )
    for number in (13, 14, 15, 16, 17, 18, 19):
        one = got(sink, f"PVT-{number}", "T1")
        assert one.read == "failed" and "No file" in one.reason
    assert got(sink, "PVT-10", "T1").read == "ok"


def test_unreachable_target_keeps_its_farm_facts(fake_context):
    def silent(_host, params):
        return [{"key": n, "value": "TimedOut"} for n in params["names"]]

    _, sink = targets(fake_context, [device()], {"pvs_target": UNREACHABLE, "pvs_ping": silent})
    assert status(sink, "PVT-03", "T1") == "unknown"
    assert got(sink, "PVT-04", "T1").value == 3
    for check in TARGET_HOST_CHECKS:
        assert got(sink, check, "T1").reason == "No connection"


def test_ping_that_cannot_run_or_errors_is_failed(fake_context):
    _, sink = targets(fake_context, [device()], {"pvs_ping": UNREACHABLE})
    assert "could not be run" in got(sink, "PVT-03", "T1").reason
    rows = [{"key": "T1.corp.example", "error": "No such host is known"}]
    _, sink = targets(fake_context, [device()], {"pvs_ping": rows})
    assert got(sink, "PVT-03", "T1").reason == "No such host is known"


def test_inactive_and_template_devices_are_not_signed_in_to(fake_context):
    off = device("T1", active=False, status="", disk_id="none", server="", disk_version=0)
    ctx, sink = targets(fake_context, [off, device("Tmpl", template=True, active=False, status="")])
    assert got(sink, "PVT-04", "T1").read == got(sink, "PVT-08", "T1").read == "not_applicable"
    assert got(sink, "PVT-10", "T1").read == "not_applicable"
    assert got(sink, "PVT-03", "T1").read == "ok"
    assert got(sink, "PVT-03", "Tmpl").read == "not_applicable"
    assert not [c for c in ctx.ps.calls if c[1] == "pvs_target"]


@pytest.mark.parametrize(
    ("text", "retries", "ram"), [("3,45", 3, 45), ("120", 120, None), ("0,0", 0, 0), (" 7 , 8 ", 7, 8)]
)
def test_status_is_two_numbers(text, retries, ram):
    assert parse_status(text) == {"retries": retries, "ram_cache_percent": ram}


@pytest.mark.parametrize(("text", "read"), [("busy", "failed"), (None, "failed"), ("", "not_applicable")])
def test_status_without_a_number(fake_context, text, read):
    _, sink = targets(fake_context, [device(status=text)])
    assert got(sink, "PVT-04", "T1").read == got(sink, "PVT-05", "T1").read == read


def test_same_device_name_twice_is_told_apart(fake_context):
    _, sink = targets(fake_context, [device(mac="a"), device(name="t1", mac="b")])
    assert entities(sink, "PVT-01") == ["T1|a", "t1|b"]


@pytest.mark.parametrize("chosen", [["desktops"], "Desktops, Other"])
def test_collection_filter(fake_context, chosen):
    _, sink = targets(
        fake_context,
        [device("T1"), device("T2", collection="Servers")],
        thresholds={"pvs_collections": chosen},
    )
    assert entities(sink, "PVT-01") == ["T1"]
    assert got(sink, "PVT-21", "S1|Servers").value == {"included": False, "devices": 1}


def test_filter_that_matches_nothing_says_so(fake_context):
    ctx, sink = targets(fake_context, [device()], thresholds={"pvs_collections": ["Nope"]})
    assert "chosen collections" in got(sink, "PVT-01", FARM).reason
    assert [c[1] for c in ctx.ps.calls] == ["pvs_farm", "pvs_farm"]


def test_machine_limit_is_reported_not_hidden(fake_context):
    ctx, sink = targets(fake_context, [device("T1"), device("T2")], max_machines=1)
    assert "1 machines" in got(sink, "PVT-10", "T2").reason
    assert len([c for c in ctx.ps.calls if c[1] == "pvs_target"]) == 1


def test_unknown_vdisk_type_gives_the_site_error(fake_context):
    _, sink = targets(
        fake_context, [device()], types=[{"row": "site_error", "site": "S1", "error": "Denied"}]
    )
    assert got(sink, "PVT-20", "T1").reason == "Denied"


def test_farm_without_devices_is_not_applicable(fake_context):
    _, sink = targets(fake_context, [])
    assert {o.read for o in sink.observations} == {"not_applicable"}


def test_pings_are_sent_in_groups(fake_context):
    many = [device(f"T{n}") for n in range(201)]
    ctx, sink = targets(fake_context, many, max_machines=0)
    assert [len(c[2]["names"]) for c in ctx.ps.calls if c[1] == "pvs_ping"] == [200, 1]
    assert len(entities(sink, "PVT-03")) == 201
