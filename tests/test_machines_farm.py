"""The machine packs, run against made-up controllers and machines."""

from __future__ import annotations

import pytest
from test_machines_helpers import (
    CONTROLLER,
    UDP_TEXT,
    ago,
    ctx_rows,
    farm,
    host_rows,
    judge,
    machine,
    one,
    status,
)  # fmt: skip

from app.models import Cancelled, RemoteError
from app.packs import machines_probe
from app.packs.machines import PACKS

PACK = {p.id: p for p in PACKS}
VDI, RDS = PACK["vda-single"], PACK["vda-multi"]
A, B = "vda1.corp.test", "vda2.corp.test"
HOST_ONLY = (
    "VDI-06",
    "VDI-07",
    "VDI-08",
    "VDI-09",
    "VDI-10",
    "VDI-14",
    "VDI-22",
    "VDI-26",
    "VDI-33",
    "VDI-38",
)


@pytest.fixture(autouse=True)
def quiet_network(monkeypatch):
    monkeypatch.setattr(machines_probe, "resolve", lambda host: ["10.0.0.1"])
    monkeypatch.setattr(machines_probe, "ping", lambda host: 0.5)
    monkeypatch.setattr(machines_probe, "share", lambda ctx, host: None)


@pytest.fixture
def run(fake_context):
    def go(pack, rows, hosts=None, ctxsession=None, thresholds=None, **config):
        answers = {"machines_broker": rows, "machines_ctxsession": ctxsession or ctx_rows(UDP_TEXT)}
        for name, answer in (hosts or {}).items():
            answers[(name, "machines_vda")] = answer
        config.setdefault("controllers", [CONTROLLER])
        ctx, sink = fake_context(answers, thresholds=thresholds, **config)
        pack.collect(ctx)
        sink.ps = ctx.ps
        return sink

    return go


def contacted(sink):
    return [host for host, script, _ in sink.ps.calls if script == "machines_vda"]


def assert_complete(sink, pack, machines):
    """Every check reports once for every machine (once for each drive on RDS-17 and RDS-18)."""
    seen = [(o.check, o.entity.split("|")[0]) for o in sink.observations]
    assert sorted(seen) == sorted((c, m) for c in pack.checks for m in machines)


def test_single_session_normal_answer(run):
    sink = run(VDI, farm(machine()), {A: host_rows()})
    assert_complete(sink, VDI, [A])
    for check, value in {
        "VDI-01": A, "VDI-02": ["10.0.0.1"], "VDI-03": "Cat A", "VDI-10": 3, "VDI-11": 4, "VDI-12": 1,
        "VDI-13": [2], "VDI-14": 16.0, "VDI-16": "10.0.20348", "VDI-17": False, "VDI-26": "Running",
        "VDI-31": "Pure H.264", "VDI-32": {"transport": "UDP", "mtu": 1480}, "VDI-34": "7.10.1",
        "VDI-35": "CD34", "VDI-36": ["ward"], "VDI-37": "AB12", "VDI-41": "hv1", "VDI-47": "Main",
    }.items():  # fmt: skip
        assert one(sink, check, A).value == value, check
    assert {status(sink, c, A) for c in VDI.checks} <= {"ok", "info", "not_applicable"}


def test_multi_session_normal_answer(run):
    sink = run(RDS, farm(machine(kind="MultiSession")), {A: host_rows()})
    assert_complete(sink, RDS, [A])
    assert one(sink, "RDS-17", f"{A}|C:").value == 50.0
    assert one(sink, "RDS-18", f"{A}|D:").value == 44.0
    assert one(sink, "RDS-11", A).value == 20.5
    assert one(sink, "RDS-55", A).value == {"sessions": 1, "users": 1}
    assert {status(sink, c, o.entity) for c in RDS.checks for o in sink.observations if o.check == c} <= {
        "ok", "info", "not_applicable",
    }  # fmt: skip


def test_each_pack_takes_only_its_own_machines(run):
    rows = farm(machine("vda1"), machine("vda2", "MultiSession"))
    assert {o.entity for o in run(VDI, rows, {A: host_rows()}).observations} == {A}


def test_unreachable_machine_reports_every_check(run):
    sink = run(VDI, farm(machine(), machine("vda2")), {A: host_rows()})
    assert_complete(sink, VDI, [A, B])
    assert status(sink, "VDI-07", B) == "warning"
    assert status(sink, "VDI-38", B) == "error"
    assert status(sink, "VDI-06", B) == "ok"
    for check in ("VDI-08", "VDI-10", "VDI-14", "VDI-26", "VDI-28", "VDI-33"):
        assert status(sink, check, B) == "unknown", check
    assert status(sink, "VDI-39", B) == "ok"
    assert status(sink, "VDI-10", A) == "ok"


def test_unreachable_multi_session_machine_keeps_its_drives(run):
    sink = run(RDS, farm(machine(kind="MultiSession")))
    assert_complete(sink, RDS, [A])
    assert status(sink, "RDS-17", f"{A}|C:") == status(sink, "RDS-18", f"{A}|D:") == "unknown"


def test_no_ping_is_unknown_and_the_rest_still_runs(run, monkeypatch):
    def silent(host):
        raise RemoteError("unreachable", "No reply to ping")

    monkeypatch.setattr(machines_probe, "ping", silent)
    sink = run(VDI, farm(machine()), {A: host_rows()})
    assert status(sink, "VDI-06", A) == "unknown"
    assert status(sink, "VDI-10", A) == "ok"


def test_share_that_does_not_open_is_a_warning(run, monkeypatch):
    def closed(ctx, host):
        raise RemoteError("denied", "The account may not open it")

    monkeypatch.setattr(machines_probe, "share", closed)
    sink = run(VDI, farm(machine()), {A: host_rows()})
    assert status(sink, "VDI-09", A) == "warning"


def test_name_lookup(run, monkeypatch):
    def lookup(host):
        if host == A:
            return []
        raise RemoteError("unreachable", "The name service did not answer")

    monkeypatch.setattr(machines_probe, "resolve", lookup)
    sink = run(VDI, farm(machine(), machine("vda2")), {A: host_rows(), B: host_rows()})
    assert status(sink, "VDI-02", A) == "warning"
    assert status(sink, "VDI-02", B) == "unknown"


FIELD_TO_CHECKS = {
    "uptime_days": ("RDS-10",), "cpu": ("RDS-12", "RDS-13", "RDS-14"), "memory_gb": ("RDS-16",),
    "os_caption": ("RDS-19",), "os_build": ("RDS-20",),
    "personality": ("RDS-21", "RDS-22", "RDS-23", "RDS-24", "RDS-25"),
    "nvidia": ("RDS-28", "RDS-29", "RDS-58"), "services": ("RDS-36", "RDS-37", "RDS-38", "RDS-39", "RDS-40"),
    "fslogix": ("RDS-38",), "upm": ("RDS-39",), "cs_driver": ("RDS-44",), "cs_version": ("RDS-41",),
    "cs_key": ("RDS-42", "RDS-43", "RDS-44", "RDS-45"), "cpu_percent": ("RDS-11",), "memory_percent": ("RDS-15",),
    "rds_expired": ("RDS-30",), "rds_grace": ("RDS-31",), "rds": ("RDS-32", "RDS-33", "RDS-34"),
    "rds_servers": ("RDS-35",),
}  # fmt: skip


@pytest.mark.parametrize("field", FIELD_TO_CHECKS)
def test_a_reading_that_errors_is_unknown_with_its_reason(run, field):
    sink = run(RDS, farm(machine(kind="MultiSession")), {A: host_rows({field: "Access is denied"})})
    assert_complete(sink, RDS, [A])
    for check in FIELD_TO_CHECKS[field]:
        assert status(sink, check, A) == "unknown", check
        assert "Access is denied" in one(sink, check, A).reason
    assert status(sink, "RDS-48", A) == "ok"


def test_failed_memory_query_is_never_zero(run):
    sink = run(RDS, farm(machine(kind="MultiSession")), {A: host_rows({"memory_percent": "Timed out"})})
    assert one(sink, "RDS-15", A).value is None


def test_a_reading_missing_from_the_answer_is_unknown(run):
    rows = [r for r in host_rows() if r["key"] != "memory_gb"]
    sink = run(VDI, farm(machine()), {A: rows})
    assert status(sink, "VDI-14", A) == "unknown"


def test_wmi_failure_is_the_wmi_checks_own_finding(run):
    sink = run(VDI, farm(machine()), {A: host_rows({"wmi": "Invalid class"})})
    assert status(sink, "VDI-08", A) == "warning"
    assert status(sink, "VDI-38", A) == "ok"


def test_empty_farm_says_so_once_for_each_check(run):
    for pack in (VDI, RDS):
        sink = run(pack, farm())
        assert [(o.check, o.entity, o.read) for o in sink.observations] == [
            (c, "All machines", "not_applicable") for c in pack.checks
        ]


def test_no_controller_answers(run):
    sink = run(VDI, RemoteError("unreachable", "The server name could not be found"))
    assert {(o.check, o.entity, o.read) for o in sink.observations} == {
        (c, "All machines", "failed") for c in VDI.checks
    }
    assert CONTROLLER in sink.observations[0].reason


def test_no_controller_is_set(run):
    sink = run(VDI, farm(), controllers=[])
    assert len(sink.observations) == len(VDI.checks)
    assert "controller" in sink.observations[0].reason.casefold()


def test_second_controller_is_used_when_the_first_is_down(run, fake_context):
    answers = {("ddc2", "machines_broker"): farm(machine()), (A, "machines_vda"): host_rows()}
    ctx, sink = fake_context(answers, controllers=["ddc1", "ddc2"])
    VDI.collect(ctx)
    assert status(sink, "VDI-39", A) == "ok"


def test_a_refused_account_is_not_tried_on_the_next_controller(fake_context):
    ctx, sink = fake_context(
        {"machines_broker": RemoteError("auth", "Refused")}, controllers=["ddc1", "ddc2"]
    )
    VDI.collect(ctx)
    assert [host for host, _, _ in ctx.ps.calls] == ["ddc1"]


def test_a_cut_off_machine_list_is_not_trusted(run):
    sink = run(VDI, farm(machine())[:-1])
    assert {o.read for o in sink.observations} == {"failed"}


def test_the_farm_is_read_once_for_all_packs(fake_context):
    ctx, sink = fake_context({"machines_broker": farm()}, controllers=[CONTROLLER])
    for pack in PACKS:
        pack.collect(ctx)
    assert len(ctx.ps.calls) == 1


def test_powered_off_machine(run):
    row = machine(power_state="Off", registration_state="Unregistered", load_index=None, kind="MultiSession")
    sink = run(RDS, farm(row))
    assert_complete(sink, RDS, [A])
    assert contacted(sink) == []
    for check in ("RDS-06", "RDS-07", "RDS-10", "RDS-11", "RDS-36", "RDS-46", "RDS-47"):
        assert status(sink, check, A) == "not_applicable", check
    assert status(sink, "RDS-48", A) == "info"


def test_missing_load_index_is_unknown(run):
    sink = run(RDS, farm(machine(kind="MultiSession", load_index=None)), {A: host_rows()})
    assert status(sink, "RDS-47", A) == "unknown"


def test_a_field_citrix_did_not_send_is_unknown_and_blank_is_not(run):
    row = machine(delivery_group=None)
    del row["hosted_on"]
    sink = run(VDI, farm(row), {A: host_rows()})
    assert status(sink, "VDI-41", A) == "unknown"
    assert status(sink, "VDI-04", A) == "warning"


def test_machine_without_a_dns_name(run):
    sink = run(VDI, farm(machine(dns_name=None)))
    name = "CORP\\vda1"
    assert_complete(sink, VDI, [name])
    assert status(sink, "VDI-01", name) == "error"
    assert status(sink, "VDI-10", name) == "unknown"
    assert contacted(sink) == []


def test_repeated_names_stay_apart(run):
    sink = run(VDI, farm(machine(uid=1), machine(uid=2)), {A: host_rows()})
    assert {o.entity for o in sink.observations if o.check == "VDI-05"} == {A, f"{A}|2"}


def test_more_machines_than_the_limit(run):
    names = [f"vda{n:03}" for n in range(12)]
    rows = farm(*(machine(n) for n in names))
    sink = run(VDI, rows, {f"{n}.corp.test": host_rows() for n in names}, max_machines=10)
    assert_complete(sink, VDI, [f"{n}.corp.test" for n in names])
    assert len(contacted(sink)) == 10
    skipped = one(sink, "VDI-10", "vda011.corp.test")
    assert skipped.read == "failed" and "12" in skipped.reason and "10" in skipped.reason
    assert status(sink, "VDI-39", "vda011.corp.test") == "ok"
    assert any("limit" in m for m in sink.messages)


def test_six_hundred_machines_all_report(run):
    names = [f"v{n:03}" for n in range(600)]
    sink = run(VDI, farm(*(machine(n, power_state="Off") for n in names)))
    assert len({o.entity for o in sink.observations}) == 600


def test_excluded_machine_is_not_contacted(run):
    sink = run(VDI, farm(machine(), machine("vda2")), {A: host_rows()}, exclusions=["VDA2*"])
    assert contacted(sink) == [A]
    assert status(sink, "VDI-10", B) == "not_applicable"


def test_without_a_windows_account_only_farm_facts_are_read(run, fake_context):
    from app.packs import machines_farm, machines_inventory

    ctx, sink = fake_context({}, kind="cloud")
    ctx.windows = None
    machines_farm.collect(ctx, "single", lambda _ctx: machines_inventory.parse(farm(machine())))
    assert_complete(sink, VDI, [A])
    assert ctx.ps.calls == []
    assert all(status(sink, c, A) == "not_applicable" for c in HOST_ONLY)
    assert status(sink, "VDI-39", A) == "ok"


def test_an_unproven_account_stops_at_the_first_refusal(fake_context):
    from app.packs import machines_farm, machines_inventory

    ctx, sink = fake_context({"machines_vda": RemoteError("auth", "Refused")}, kind="cloud")
    rows = farm(*(machine(f"v{n}") for n in range(20)))
    machines_farm.collect(ctx, "single", lambda _ctx: machines_inventory.parse(rows))
    assert len(ctx.ps.calls) == 1
    assert_complete(sink, VDI, [f"v{n}.corp.test" for n in range(20)])


def test_cancel_stops_the_pack(fake_context):
    ctx, _ = fake_context({"machines_broker": farm(machine())}, controllers=[CONTROLLER])
    ctx._cancel.set()
    with pytest.raises(Cancelled):
        VDI.collect(ctx)


# Maintenance ---------------------------------------------------------------
def test_maintenance_names_the_person(run):
    rows = farm(machine(maintenance=True, maintenance_message="Patching"))
    rows.insert(2, {"row": "maintenance", "machine": "corp\\VDA1", "user": "CORP\\admin"})
    sink = run(VDI, rows, {A: host_rows()})
    text = judge("VDI-40", one(sink, "VDI-40", A).value).text
    assert "CORP\\admin" in text and "Patching" in text


def test_unread_log_still_shows_maintenance_mode(run):
    rows = farm(machine(maintenance=True))
    rows.insert(2, {"row": "error", "part": "maintenance", "error": "No permission"})
    sink = run(VDI, rows, {A: host_rows()})
    assert status(sink, "VDI-40", A) == "warning"
    assert "No permission" in judge("VDI-40", one(sink, "VDI-40", A).value).text


# Write cache ---------------------------------------------------------------
def pvs(kind="9"):
    return {
        "file": "Personality.ini",
        "cache_type": kind,
        "is_mcs": False,
        "disk_name": "Gold",
        "disk_mode": "S",
    }


@pytest.mark.parametrize(
    ("personality", "catalog_cache", "errors", "expected"),
    [
        ({"file": None}, False, {}, "not_applicable"),
        ({"file": None}, True, {}, "ok"),
        ({"file": None}, None, {}, "unknown"),
        ({"file": None}, True, {"wc_drive": "Timed out"}, "unknown"),
        (pvs("9"), False, {}, "ok"),
        (pvs("9"), False, {"wc_drive": "Timed out"}, "unknown"),
        (pvs("1"), True, {}, "not_applicable"),
        ({"file": None}, False, {"personality": "Access is denied"}, "not_applicable"),
    ],
)
def test_write_cache_is_judged_only_where_one_is_expected(run, personality, catalog_cache, errors, expected):
    hosts = {A: host_rows(errors, personality=personality)}
    sink = run(VDI, farm(machine(), write_back_cache=catalog_cache), hosts)
    assert status(sink, "VDI-22", A) == expected


def test_absent_write_cache_drive_is_a_warning(run):
    gone = {"drive": "D", "present": False, "label": None, "free_percent": None}
    sink = run(VDI, farm(machine()), {A: host_rows(personality=pvs(), wc_drive=gone)})
    assert status(sink, "VDI-22", A) == "warning"


def test_personality_values(run):
    sink = run(VDI, farm(machine()), {A: host_rows(personality=pvs("12"))})
    assert one(sink, "VDI-17", A).value is True
    assert one(sink, "VDI-18", A).value == 12
    assert one(sink, "VDI-19", A).value == "Gold"
    assert one(sink, "VDI-21", A).value == "Standard"
    assert one(sink, "VDI-23", A).value == {"kind": "pvs", "size_gb": 5.0}


def test_cache_file_that_is_missing_is_unknown_and_type_4_has_none(run):
    empty = {"vdiskdif.vhdx": None, "mcsdif.vhdx": None}
    sink = run(VDI, farm(machine()), {A: host_rows(personality=pvs(), wc_files=empty)})
    assert status(sink, "VDI-23", A) == "unknown"
    sink = run(VDI, farm(machine()), {A: host_rows(personality=pvs("4"), wc_files=empty)})
    assert status(sink, "VDI-23", A) == "not_applicable"


def test_an_unreadable_cache_type_is_unknown(run):
    sink = run(VDI, farm(machine()), {A: host_rows(personality=pvs("banana"))})
    assert status(sink, "VDI-18", A) == status(sink, "VDI-22", A) == "unknown"


# NVIDIA --------------------------------------------------------------------
def gpu(licensed="NVIDIA RTX Virtual Workstation"):
    return {
        "present": True,
        "gpus": [{"name": "GRID", "type": 4, "features": ["0_vWS"], "products": [licensed], "statuses": [1]}],
        "driver": "verDisplayDriver = 5516100;",
        "license_server": "lic1",
        "license_port": "443",
    }


def test_nvidia_uses_the_latest_licence_event(run):
    lines = ["Failed to acquire license from lic1", "License acquired successfully", "heartbeat"]
    log = {"found": True, "lines": lines}
    sink = run(VDI, farm(machine()), {A: host_rows(nvidia=gpu(), nvidia_log=log)})
    assert status(sink, "VDI-25", A) == "ok"
    assert one(sink, "VDI-24", A).value == "551.61"
    assert one(sink, "VDI-48", A).value["gpus"][0]["type"] == "Tesla"


def test_missing_nvidia_log_is_unknown_and_unlicensable_does_not_apply(run):
    sink = run(VDI, farm(machine()), {A: host_rows(nvidia=gpu())})
    assert status(sink, "VDI-25", A) == "unknown"
    sink = run(VDI, farm(machine()), {A: host_rows(nvidia=gpu("N/A"))})
    assert status(sink, "VDI-25", A) == "not_applicable"
    sink = run(VDI, farm(machine()), {A: host_rows()})
    assert status(sink, "VDI-24", A) == status(sink, "VDI-48", A) == "not_applicable"


# CrowdStrike and session ---------------------------------------------------
def test_crowdstrike_not_installed_does_not_apply(run):
    rows = host_rows(services={"Spooler": {"state": "Running", "start": "Auto"}, "CSFalconService": None})
    sink = run(VDI, farm(machine()), {A: rows})
    assert {status(sink, f"VDI-{n}", A) for n in range(33, 38)} == {"not_applicable"}
    assert status(sink, "VDI-26", A) == "ok"
    assert status(sink, "VDI-27", A) == "unknown"


def test_stopped_sensor_is_an_error(run):
    sink = run(VDI, farm(machine()), {A: host_rows(cs_driver="Stopped")})
    assert status(sink, "VDI-33", A) == "error"


def test_no_session_means_no_display_mode_or_mtu(run):
    sink = run(VDI, farm(machine(session_user=None, session_count=0)), {A: host_rows()})
    assert status(sink, "VDI-31", A) == status(sink, "VDI-32", A) == "not_applicable"


def test_unknown_ctxsession_text_is_unknown(run):
    sink = run(VDI, farm(machine()), {A: host_rows()}, ctxsession=ctx_rows("Something else"))
    assert status(sink, "VDI-32", A) == "unknown"


@pytest.mark.parametrize(
    ("found", "mode"),
    [
        ({"encoder": ["DeepCompressionV2Encoder"]}, "H.264 + Lossless"),
        (
            {"encoder": ["CompatibilityEncoder"], "codec": ["For actively changing regions"]},
            "Selective H.264",
        ),
        ({"encoder": ["CompatibilityEncoder"], "legacy": ["Active"]}, "Legacy graphics"),
        ({"legacy": ["Active"], "dcr": ["TRUE"]}, "Desktop composition redirection"),
        ({}, "Not recognised"),
    ],
)
def test_display_mode(found, mode):
    from app.packs.machines_hosts import display_mode

    assert display_mode(found) == mode


# RDS licensing and drives --------------------------------------------------
def test_enterprise_multi_session_has_no_rds_licensing(run):
    rows = host_rows(os_caption="Microsoft Windows 11 Enterprise multi-session", rds_grace=0)
    sink = run(RDS, farm(machine(kind="MultiSession")), {A: rows})
    assert {status(sink, f"RDS-{n}", A) for n in range(30, 36)} == {"not_applicable"}


def test_zero_grace_days_need_the_other_licensing_facts(run):
    many = farm(machine(kind="MultiSession"))
    assert status(run(RDS, many, {A: host_rows(rds_grace=0)}), "RDS-31", A) == "ok"
    assert status(run(RDS, many, {A: host_rows(rds_grace=0, rds_expired=1)}), "RDS-31", A) == "error"
    broken = host_rows({"rds_servers": "Access is denied"}, rds_grace=0)
    assert status(run(RDS, many, {A: broken}), "RDS-31", A) == "unknown"


def test_each_drive_has_its_own_row(run):
    rows = [*host_rows(disk_D={"present": True, "free_percent": 0}), {"key": "disk_E", "error": "Timed out"}]
    sink = run(RDS, farm(machine(kind="MultiSession")), {A: rows}, thresholds={"vda_data_drives": "d:, E, C"})
    assert status(sink, "RDS-17", f"{A}|C:") == "ok"
    assert status(sink, "RDS-18", f"{A}|D:") == "error"
    assert status(sink, "RDS-18", f"{A}|E:") == "unknown"
    assert [p["drives"] for _, s, p in sink.ps.calls if s == "machines_vda"] == [["C", "D", "E"]]


def test_a_drive_that_is_not_there_is_not_shown_as_healthy(run):
    rows = host_rows(disk_D={"present": False, "free_percent": None})
    sink = run(RDS, farm(machine(kind="MultiSession")), {A: rows})
    assert status(sink, "RDS-18", f"{A}|D:") == "unknown"


def test_long_unused_machine(run):
    sink = run(VDI, farm(machine(last_connection=ago(days=95))), {A: host_rows()})
    assert status(sink, "VDI-46", A) == "error"
    sink = run(VDI, farm(machine(last_connection=None)), {A: host_rows()})
    assert status(sink, "VDI-46", A) == "info"


def test_unknown_windows_edition_leaves_licensing_unknown(run):
    sink = run(RDS, farm(machine(kind="MultiSession")), {A: host_rows(os_caption=None)})
    assert_complete(sink, RDS, [A])
    unread = [o for o in sink.observations if "edition is not known" in str(o.reason)]
    assert len(unread) == 6 and {o.read for o in unread} == {"failed"}
