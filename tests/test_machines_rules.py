"""Every rule for machines and sessions, at each status it can give."""

from __future__ import annotations

import pytest
from test_machines_helpers import BY_ID, judge

from app.packs.machines import CHECKS, PACKS

EXPECTED = {
    *(f"VDI-{n:02}" for n in range(1, 49)),
    *(f"RDS-{n:02}" for n in range(1, 59)),
    *(f"STK-{n:02}" for n in range(1, 20)),
    *(f"ICA-{n:02}" for n in range(1, 9)),
}
SAME = {  # single-session check: its multi-session twin
    "VDI-01": "RDS-01", "VDI-02": "RDS-02", "VDI-04": "RDS-04", "VDI-05": "RDS-05", "VDI-06": "RDS-06",
    "VDI-07": "RDS-07", "VDI-08": "RDS-08", "VDI-09": "RDS-09", "VDI-10": "RDS-10", "VDI-11": "RDS-12",
    "VDI-13": "RDS-14", "VDI-14": "RDS-16", "VDI-17": "RDS-21", "VDI-18": "RDS-22", "VDI-20": "RDS-24",
    "VDI-22": "RDS-26", "VDI-23": "RDS-27", "VDI-25": "RDS-29", "VDI-26": "RDS-36", "VDI-27": "RDS-37",
    "VDI-28": "RDS-38", "VDI-29": "RDS-39", "VDI-30": "RDS-40", "VDI-33": "RDS-44", "VDI-37": "RDS-45",
    "VDI-38": "RDS-46", "VDI-39": "RDS-48", "VDI-40": "RDS-49", "VDI-41": "RDS-51", "VDI-42": "RDS-50",
    "VDI-45": "RDS-53", "VDI-46": "RDS-56", "VDI-48": "RDS-58",
}  # fmt: skip


def wc(free=60, present=True, label="WCDisk"):
    return {"drive": "D", "present": present, "label": label, "free_percent": free}


def svc(state, start="Auto"):
    return {"state": state, "start": start}


def fsl(enabled, one="Running", two="Running"):
    return {
        "services": {"frxsvc": one, "frxccds": two},
        "enabled": enabled,
        "office_enabled": None,
        "locations": [],
    }


def upm(active, service="Running"):
    return {"service": service, "active": active, "source": "policy" if active is not None else ""}


def wem(one="Running", registered=True, start="Auto"):
    return {
        "services": {"WemAgentSvc": svc(one, start), "WemLogonSvc": svc("Running", start)},
        "registered": registered,
        "configuration_set": "",
    }


def cs(service="Running", driver="Running", aid=True):
    return {"service": service, "driver": driver, "has_agent_id": aid}


def reg(state, power="On"):
    return {"registration": state, "power": power}


def ver(version, state="Registered", power="On"):
    return {"version": version, "registration": state, "power": power}


def last(days):
    return {"last": None if days is None else "2026-01-01T00:00:00Z", "days_ago": days}


VDI_CASES = [
    ("VDI-01", "vda1.corp.test", "info"), ("VDI-01", "", "error"),
    ("VDI-02", ["10.0.0.1"], "info"), ("VDI-02", [], "warning"),
    ("VDI-04", "Group A", "info"), ("VDI-04", "", "warning"),
    ("VDI-05", "On", "ok"), ("VDI-05", "Unmanaged", "ok"), ("VDI-05", "Off", "info"),
    ("VDI-05", "Unknown", "error"), ("VDI-05", "Suspended", "error"),
    ("VDI-06", 0.7, "ok"),
    ("VDI-07", {"ok": True, "detail": ""}, "ok"), ("VDI-07", {"ok": False, "detail": "x"}, "warning"),
    ("VDI-08", {"ok": True, "detail": ""}, "ok"), ("VDI-08", {"ok": False, "detail": "x"}, "warning"),
    ("VDI-09", {"ok": True, "detail": ""}, "ok"), ("VDI-09", {"ok": False, "detail": "x"}, "warning"),
    ("VDI-10", 7, "ok"), ("VDI-10", 8, "warning"), ("VDI-10", 21, "warning"), ("VDI-10", 22, "error"),
    ("VDI-11", 1, "warning"), ("VDI-11", 2, "info"), ("VDI-11", 0, "unknown"),
    ("VDI-13", [2, 2], "info"),
    ("VDI-14", 4.0, "info"), ("VDI-14", 3.9, "warning"), ("VDI-14", 2.0, "warning"), ("VDI-14", 1.9, "error"),
    ("VDI-17", True, "ok"), ("VDI-17", False, "info"), ("VDI-20", True, "ok"), ("VDI-20", False, "info"),
    *(("VDI-18", n, "ok") for n in (9, 12)), *(("VDI-18", n, "warning") for n in (3, 4)),
    *(("VDI-18", n, "error") for n in (0, 1, 7, 8, 10, 11)), ("VDI-18", 6, "unknown"),
    ("VDI-22", wc(15), "ok"), ("VDI-22", wc(14), "warning"), ("VDI-22", wc(9), "warning"),
    ("VDI-22", wc(present=False), "warning"), ("VDI-22", wc(label="Data"), "warning"),
    ("VDI-22", wc(None), "unknown"),
    ("VDI-23", {"kind": "pvs", "size_gb": 19.9}, "ok"), ("VDI-23", {"kind": "pvs", "size_gb": 20.0}, "warning"),
    ("VDI-23", {"kind": "pvs", "size_gb": 32.0}, "warning"),
    ("VDI-23", {"kind": "mcs", "size_gb": 32.0}, "ok"), ("VDI-23", {"kind": "mcs", "size_gb": 40.0}, "warning"),
    ("VDI-25", "License acquired successfully", "ok"), ("VDI-25", "x License renewed successfully.", "ok"),
    ("VDI-25", "Platform detection successful", "ok"), ("VDI-25", "Failed to acquire license", "error"),
    ("VDI-25", "License has expired", "error"), ("VDI-25", "", "error"), ("VDI-25", "Other text", "error"),
    ("VDI-26", "Running", "ok"), ("VDI-26", "Stopped", "error"), ("VDI-26", "Not installed", "error"),
    ("VDI-27", "Running", "ok"), ("VDI-27", "Stopped", "error"),
    ("VDI-28", fsl(1), "ok"), ("VDI-28", fsl(1, "Stopped"), "error"), ("VDI-28", fsl(1, two="Stopped"), "error"),
    ("VDI-28", fsl(0), "info"), ("VDI-28", fsl(None), "info"),
    ("VDI-28", fsl(1, "Not installed", "Not installed"), "info"),
    ("VDI-29", upm(1), "ok"), ("VDI-29", upm(0), "info"), ("VDI-29", upm(None), "info"),
    ("VDI-29", upm(1, "Stopped"), "info"), ("VDI-29", upm(1, "Not installed"), "info"),
    ("VDI-30", wem(), "ok"), ("VDI-30", wem("Stopped"), "error"), ("VDI-30", wem(registered=False), "info"),
    ("VDI-30", wem(registered=None), "unknown"), ("VDI-30", wem("Stopped", registered=None), "error"),
    ("VDI-30", wem("Stopped", start="Disabled"), "info"),
    ("VDI-32", {"transport": "UDP", "mtu": 1480}, "info"), ("VDI-32", {"transport": "TCP", "mtu": None}, "info"),
    ("VDI-33", cs(), "ok"), ("VDI-33", cs(service="Stopped"), "error"), ("VDI-33", cs(driver="Stopped"), "error"),
    ("VDI-33", cs(aid=False), "warning"), ("VDI-37", "", "info"),
    ("VDI-38", {"ok": True, "detail": ""}, "ok"), ("VDI-38", {"ok": False, "detail": "x"}, "error"),
    ("VDI-39", reg("Registered"), "ok"), ("VDI-39", reg("Initializing"), "warning"),
    ("VDI-39", reg("Unregistered"), "error"), ("VDI-39", reg("Unregistered", "Off"), "info"),
    ("VDI-39", reg("AgentError"), "error"),
    ("VDI-40", {"on": True, "user": "a", "message": "m", "note": ""}, "warning"),
    ("VDI-40", {"on": False, "user": None, "message": None, "note": ""}, "ok"),
    ("VDI-41", "", "info"),
    ("VDI-42", ver("2402.0.1"), "info"), ("VDI-42", ver("2311.0"), "warning"), ("VDI-42", ver(""), "info"),
    ("VDI-42", ver("2311.0", "Unregistered"), "info"), ("VDI-42", ver("2311.0", power="Off"), "info"),
    ("VDI-45", {"out_of_date": True, "power": "On"}, "error"),
    ("VDI-45", {"out_of_date": False, "power": "On"}, "ok"),
    ("VDI-45", {"out_of_date": True, "power": "Off"}, "info"),
    ("VDI-46", last(None), "info"), ("VDI-46", last(30.0), "ok"), ("VDI-46", last(30.5), "warning"),
    ("VDI-46", last(90.0), "warning"), ("VDI-46", last(90.5), "error"),
    ("VDI-48", {"gpus": [], "driver": "551.61", "license_server": ""}, "info"),
]  # fmt: skip


def grace(days, expired=0, kind=4, servers=("lic1",)):
    return {
        "days": days,
        "expired_events": expired,
        "licensing_type": kind,
        "license_servers": None if servers is None else list(servers),
    }


RDS_CASES = [
    ("RDS-11", 74.9, "ok"), ("RDS-11", 75, "warning"), ("RDS-11", 85, "error"),
    ("RDS-15", 74, "ok"), ("RDS-15", 75, "warning"), ("RDS-15", 85, "error"), ("RDS-15", None, "unknown"),
    ("RDS-17", 15, "ok"), ("RDS-17", 14.9, "warning"), ("RDS-17", 5, "warning"), ("RDS-17", 4.9, "error"),
    ("RDS-17", 0, "error"), ("RDS-18", 15, "ok"), ("RDS-18", 14.9, "warning"), ("RDS-18", 0, "error"),
    ("RDS-30", 0, "info"), ("RDS-30", 2, "error"),
    ("RDS-31", grace(10), "ok"), ("RDS-31", grace(9), "warning"), ("RDS-31", grace(5), "warning"),
    ("RDS-31", grace(4), "error"), ("RDS-31", grace(100, expired=1), "error"),
    ("RDS-31", grace(0), "ok"), ("RDS-31", grace(0, kind=5), "error"), ("RDS-31", grace(0, servers=()), "error"),
    ("RDS-31", grace(0, expired=3), "error"), ("RDS-31", grace(0, kind=None), "unknown"),
    ("RDS-31", grace(0, servers=None), "unknown"), ("RDS-31", grace(0, expired=None), "unknown"),
    ("RDS-31", grace(20, expired=None), "ok"),
    ("RDS-32", 1, "ok"), ("RDS-32", 0, "error"),
    ("RDS-33", "Per User", "info"), ("RDS-33", "", "error"), ("RDS-33", "Unknown", "error"),
    ("RDS-34", 4, "info"), ("RDS-34", 2, "info"), ("RDS-34", 5, "warning"),
    ("RDS-35", ["lic1"], "info"), ("RDS-35", [], "error"),
    ("RDS-47", 5999, "ok"), ("RDS-47", 6000, "warning"), ("RDS-47", 8500, "error"),
    ("RDS-55", {"sessions": 3, "users": 2}, "error"), ("RDS-55", {"sessions": 2, "users": 2}, "info"),
]  # fmt: skip


def facts(**changes):
    base = {
        "state": "Disconnected", "app_state": "Desktop", "user": "CORP\\pat", "brokering_user": "CORP\\pat",
        "logon_in_progress": False, "connection_mode": "Brokered", "hours_since_change": 1.0,
        "hours_since_brokering": 2.0, "brokering_duration_ms": 900, "establishment_duration_ms": 5000,
    }  # fmt: skip
    return {**base, **changes}


NO_USER = {"state": "Connected", "user": "", "logon_in_progress": True}
OLD = {"hours_since_change": 9.0, "hours_since_brokering": 9.0}
SESSION_CASES = [
    ("STK-01", facts(**NO_USER, hours_since_change=0.2), "warning"),
    ("STK-01", facts(**NO_USER, hours_since_change=0.1), "ok"),
    ("STK-01", facts(**NO_USER, hours_since_change=None), "unknown"),
    ("STK-02", facts(app_state="PreLogon", hours_since_change=0.2), "warning"),
    ("STK-02", facts(app_state="PreLogon", hours_since_change=0.1), "ok"),
    ("STK-03", facts(hours_since_change=8.01), "warning"), ("STK-03", facts(hours_since_change=7.99), "ok"),
    ("STK-03", facts(state="Active", hours_since_change=20.0), "ok"),
    ("STK-03", facts(hours_since_change=None), "unknown"),
    ("STK-04", facts(connection_mode="Unbrokered", hours_since_change=9.0), "warning"),
    ("STK-04", facts(hours_since_change=9.0), "ok"),
    ("STK-05", facts(**OLD), "warning"), ("STK-05", facts(**OLD, state="Active"), "info"),
    ("STK-05", facts(**OLD, brokering_duration_ms=0), "ok"),
    ("STK-06", facts(hours_since_brokering=9.0), "warning"),
    ("STK-06", facts(hours_since_brokering=9.0, state="Active"), "info"),
    ("STK-06", facts(hours_since_brokering=9.0, establishment_duration_ms=None), "ok"),
    ("STK-06", facts(hours_since_brokering=None), "ok"),
    *((f"STK-0{n}", {"sessions_checked": 12}, "ok") for n in range(1, 7)),
    ("STK-10", {"user": "a", "brokering_user": ""}, "info"),
    ("STK-10", {"user": "", "brokering_user": "a"}, "warning"),
    ("STK-10", {"user": "", "brokering_user": ""}, "error"),
    ("STK-11", "Connected", "warning"), ("STK-11", "Active", "ok"),
    ("STK-12", "PreLogon", "warning"), ("STK-12", "Desktop", "ok"),
    ("STK-13", facts(hours_since_change=8.1), "error"), ("STK-13", facts(hours_since_change=7.9), "ok"),
    ("STK-13", facts(**OLD, state="Connected"), "error"), ("STK-13", facts(**OLD, state="Active"), "info"),
    ("STK-13", facts(state="Connected", hours_since_change=0.2), "error"),
    ("STK-13", facts(state="Active", app_state="PreLogon", hours_since_change=0.2), "error"),
    ("STK-13", facts(hours_since_change=None), "unknown"),
    ("STK-14", True, "error"), ("STK-14", False, "ok"), ("STK-15", True, "error"), ("STK-15", False, "ok"),
    ("STK-16", "127.0.0.1", "warning"), ("STK-16", "10.0.0.9", "ok"),
    ("STK-17", "Unbrokered", "warning"), ("STK-17", "Brokered", "ok"),
    ("STK-18", "Console", "error"), ("STK-18", "RDP", "warning"), ("STK-18", "HDX", "ok"),
]  # fmt: skip


@pytest.mark.parametrize(("check", "value", "expected"), [*VDI_CASES, *RDS_CASES, *SESSION_CASES])
def test_rule_gives_the_listed_status(check, value, expected):
    assert judge(check, value).status == expected
    if check in SAME:
        assert judge(SAME[check], value).status == expected


@pytest.mark.parametrize("check", sorted(EXPECTED))
def test_info_only_checks_never_raise_a_fault(check):
    tested = {c for c, _, _ in [*VDI_CASES, *RDS_CASES, *SESSION_CASES]}
    if check in tested | {SAME[c] for c in tested if c in SAME}:
        return
    assert judge(check, "text").status == "info"


def test_flags_and_limits_can_be_changed_per_site():
    assert judge("VDI-22", wc(9), vda_write_cache_error_as_warning=False).status == "error"
    assert judge("VDI-22", wc(present=False), vda_write_cache_error_as_warning=False).status == "error"
    assert (
        judge("VDI-23", {"kind": "pvs", "size_gb": 32.0}, vda_write_cache_error_as_warning=False).status
        == "error"
    )
    assert judge("RDS-36", "Stopped", vda_print_service_warning_only=True).status == "warning"
    assert judge("VDI-42", ver("2311.0"), vda_supported_versions=["2311.*"]).status == "info"
    assert judge("STK-03", facts(hours_since_change=5.0), stuck_session_hours=4).status == "warning"


def test_write_cache_sizes_compare_as_numbers():
    limits = {"vda_pvs_write_cache_max_gb": 10, "vda_write_cache_error_as_warning": False}
    assert judge("VDI-23", {"kind": "pvs", "size_gb": 5.2}, **limits).status == "warning"
    assert judge("VDI-23", {"kind": "pvs", "size_gb": 10.0}, **limits).status == "error"


def test_long_running_is_named():
    assert "long-running" in judge("STK-05", facts(**OLD, state="Active")).text.casefold()


def test_every_listed_check_is_defined_once_for_both_kinds():
    assert sorted(c.id for c in CHECKS) == sorted(EXPECTED)
    for check in CHECKS:
        assert check.kinds == frozenset({"onprem", "cloud"}) and not check.needs_pvs
        assert check.value_doc and check.title


def test_packs_hold_exactly_their_own_checks():
    prefixes = {"vda-single": "VDI", "vda-multi": "RDS", "stuck": "STK", "protocol": "ICA"}
    assert {p.id for p in PACKS} == set(prefixes)
    for pack in PACKS:
        assert set(pack.checks) == {c for c in BY_ID if c.startswith(prefixes[pack.id])}


def test_a_shared_limit_has_one_default():
    seen: dict = {}
    for check in CHECKS:
        for name, value in check.thresholds.items():
            assert seen.setdefault(name, value) == value, name
