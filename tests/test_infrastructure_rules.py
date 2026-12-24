"""Every infrastructure judge, with each status it can give, and the list of checks itself."""

from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.packs import infra_rules as rules
from app.packs.infrastructure import CHECKS, PACKS

BY_ID = {check.id: check for check in CHECKS}
LIST = Path(__file__).parents[1] / "docs/check-list.md"
FAMILIES = {"SITE", "DDC", "CC", "SF", "LIC", "CAT", "DG", "TAG", "FAIL", "HYP"}


def day(offset: float) -> str:
    return (datetime.now(UTC) + timedelta(days=offset, hours=1 if offset >= 0 else -1)).isoformat()


def judged(check: str, value, **limits):
    return BY_ID[check].judge(value, {**BY_ID[check].thresholds, **limits})


# The list --------------------------------------------------------------------
def listed() -> dict[str, frozenset[str]]:
    kinds = {
        "both": frozenset({"onprem", "cloud"}),
        "onprem": frozenset({"onprem"}),
        "cloud": frozenset({"cloud"}),
    }
    found = {}
    for line in LIST.read_text(encoding="utf-8").splitlines():
        row = re.match(r"\| ([A-Z]+)-(\d+) \| [^|]+ \| ([a-z]+)", line)
        if row and row[1] in FAMILIES:
            found[f"{row[1]}-{row[2]}"] = kinds[row[3]]
    return found


def test_every_listed_check_is_defined_once_with_its_kinds():
    assert len(listed()) == 154
    assert {check.id: check.kinds for check in CHECKS} == listed()
    assert len(CHECKS) == len(BY_ID)
    assert not any(check.needs_pvs for check in CHECKS)


def test_every_check_is_in_exactly_one_pack():
    assert Counter(id for pack in PACKS for id in pack.checks) == Counter(list(BY_ID))
    assert [pack.id for pack in PACKS] == [
        "site", "controllers", "connectors", "storefront", "licensing", "catalogs", "groups", "failures",
        "hypervisors",
    ]  # fmt: skip


def test_a_limit_has_the_same_default_wherever_it_is_used():
    for name in {name for check in CHECKS for name in check.thresholds}:
        assert len({repr(c.thresholds[name]) for c in CHECKS if name in c.thresholds}) == 1, name


def test_every_check_describes_its_value():
    assert all(check.value_doc and check.title for check in CHECKS)


# The judges ------------------------------------------------------------------
HEALTHY_SENSOR = {"service": "Running", "driver": "Running", "agent_id": True}
LAS = {"uses_las": True, "status": "OK", "server_answers": True}
CASES = [
    ("SITE-01", {"80": True, "443": True}, "ok"),
    ("SITE-01", {"80": False, "443": True}, "error"),
    ("SITE-01", {"80": True, "443": False}, "error"),
    ("SITE-01", {"80": True, "443": None}, "unknown"),
    ("SITE-03", "Server=sql1", "info"),
    ("SITE-09", "PLT", "info"),
    ("DDC-03", "Success", "ok"),
    ("DDC-03", "TimedOut", "unknown"),
    ("DDC-04", "HTTP/1.1 100 Continue", "ok"),
    ("DDC-04", "HTTP/1.1 404 Not Found", "error"),
    ("DDC-04", "No answer", "error"),
    ("DDC-04", 5, "unknown"),
    ("DDC-05", "Active", "ok"),
    ("DDC-05", "Failed", "error"),
    ("DDC-08", HEALTHY_SENSOR, "ok"),
    ("DDC-08", {**HEALTHY_SENSOR, "service": "Stopped"}, "warning"),
    ("DDC-08", {**HEALTHY_SENSOR, "driver": "Stopped"}, "warning"),
    ("DDC-08", {**HEALTHY_SENSOR, "agent_id": False}, "warning"),
    ("DDC-13", 74.99, "ok"),
    ("DDC-13", 75, "warning"),
    ("DDC-13", 85, "error"),
    ("DDC-13", "85", "unknown"),
    ("DDC-14", 2, "info"),
    ("DDC-14", 1, "warning"),
    ("DDC-14", 0, "unknown"),
    ("DDC-17", 74.99, "ok"),
    ("DDC-17", 75, "warning"),
    ("DDC-17", 85, "error"),
    ("DDC-18", 4, "info"),
    ("DDC-18", 3.99, "warning"),
    ("DDC-18", 2, "warning"),
    ("DDC-18", 1.99, "error"),
    ("DDC-18", 0, "unknown"),
    ("DDC-19", 15, "ok"),
    ("DDC-19", 14.99, "warning"),
    ("DDC-19", 5, "warning"),
    ("DDC-19", 4.99, "error"),
    ("DDC-22", 1, "ok"),
    ("DDC-22", 0.99, "warning"),
    ("DDC-22", -1, "unknown"),
    ("CC-04", {"CitrixA": "Running"}, "ok"),
    ("CC-04", {"CitrixA": "Running", "CitrixB": "Stopped"}, "error"),
    ("CC-04", {}, "unknown"),
    ("LIC-02", "2025-06-15T00:00:00Z", "info"),
    ("LIC-02", "2025.99", "unknown"),
    ("LIC-05", {"in_use": 9, "quantity": 10}, "info"),
    ("LIC-05", {"in_use": 10, "quantity": 10}, "error"),
    ("LIC-05", {"in_use": None, "quantity": 10}, "unknown"),
    ("LIC-06", {"available": 1, "quantity": 10}, "ok"),
    ("LIC-06", {"available": 0, "quantity": 10}, "error"),
    ("LIC-06", {"available": 0, "quantity": None}, "unknown"),
    ("LIC-11", {"quantity": 10, "source": "las"}, "info"),
    ("LIC-11", {"quantity": "x", "source": "las"}, "unknown"),
    ("LIC-12", {"in_use": 89, "quantity": 100, "source": "las"}, "info"),
    ("LIC-12", {"in_use": 90, "quantity": 100, "source": "las"}, "warning"),
    ("LIC-12", {"in_use": 100, "quantity": 100, "source": "las"}, "error"),
    ("LIC-12", {"in_use": 0, "quantity": 0, "source": "las"}, "info"),
    ("LIC-12", {"in_use": "1", "quantity": 0, "source": "las"}, "unknown"),
    ("LIC-13", {"available": 1, "quantity": 10}, "ok"),
    ("LIC-13", {"available": 0, "quantity": 10}, "error"),
    ("LIC-14", day(91), "ok"),
    ("LIC-14", day(90), "warning"),
    ("LIC-14", day(31), "warning"),
    ("LIC-14", day(30), "error"),
    ("LIC-14", day(-1), "error"),
    ("LIC-14", "", "info"),
    ("LIC-14", "Permanent", "unknown"),
    ("LIC-15", day(1), "info"),
    ("LIC-15", day(-1), "error"),
    ("LIC-15", "", "info"),
    ("LIC-15", "junk", "unknown"),
    ("LIC-18", day(11), "ok"),
    ("LIC-18", day(10), "warning"),
    ("LIC-18", day(3), "error"),
    ("LIC-18", day(-1), "error"),
    ("LIC-18", "", "unknown"),
    ("LIC-19", False, "ok"),
    ("LIC-19", True, "error"),
    ("LIC-20", "n/a", "info"),
    ("LIC-20", 12, "warning"),
    ("LIC-21", LAS, "ok"),
    ("LIC-21", {**LAS, "status": "NotConnected"}, "warning"),
    ("LIC-21", {**LAS, "server_answers": False}, "error"),
    ("LIC-21", {**LAS, "status": "NotConnected", "server_answers": None}, "error"),
    ("LIC-21", {**LAS, "uses_las": False}, "unknown"),
    ("LIC-22", "Activated", "ok"),
    ("LIC-22", "NotActivated", "warning"),
    ("LIC-22", "N/A", "info"),
    ("LIC-23", day(11), "ok"),
    ("LIC-23", day(10), "warning"),
    ("LIC-23", day(3), "error"),
    ("LIC-23", "", "info"),
    ("LIC-24", {"A": day(200)}, "ok"),
    ("LIC-24", {"A": day(200), "B": day(60)}, "warning"),
    ("LIC-24", {"A": day(60), "B": day(-5)}, "error"),
    ("LIC-24", {"A": "", "B": "junk"}, "info"),
    ("LIC-25", {"A": day(10)}, "error"),
    ("LIC-26", 10, "info"),
    ("CAT-04", 0, "info"),
    ("CAT-04", 1, "warning"),
    ("CAT-04", "1", "unknown"),
    ("CAT-09", "XDHyp:\\HostingUnits\\H\\Gold.vm\\Base.snapshot", "info"),
    ("CAT-10", day(-89), "info"),
    ("CAT-10", day(-91), "warning"),
    ("CAT-10", "junk", "unknown"),
    ("CAT-14", {"current": "L7_20", "versions": {"2402.0.1": 3}}, "warning"),
    ("CAT-14", {"current": "L7_20", "versions": {"2402.0.1": 3, "1912.0.9": 1}}, "info"),
    ("CAT-14", {"current": "L7_20", "versions": {}}, "info"),
    ("CAT-14", {"current": "L7_20", "versions": {"": 2}}, "info"),
    ("DG-06", {"shutdown": True, "session_support": "MultiSession"}, "error"),
    ("DG-06", {"shutdown": True, "session_support": "SingleSession"}, "info"),
    ("DG-06", {"shutdown": False, "session_support": "MultiSession"}, "info"),
    ("DG-09", 1, "ok"),
    ("DG-09", 0, "warning"),
    ("DG-09", -1, "unknown"),
    ("DG-10", True, "ok"),
    ("DG-10", False, "warning"),
    ("DG-11", {"on": False, "user": None, "message": ""}, "ok"),
    ("DG-11", {"on": True, "user": None, "message": ""}, "warning"),
    ("DG-11", {"on": "?", "user": None, "message": ""}, "unknown"),
    ("DG-12", {"count": 0, "in_maintenance": False}, "ok"),
    ("DG-12", {"count": 1, "in_maintenance": False}, "warning"),
    ("DG-12", {"count": 1, "in_maintenance": True}, "info"),
    ("DG-12", {"count": None, "in_maintenance": True}, "unknown"),
    ("DG-13", 0, "ok"),
    ("DG-13", 1, "error"),
    ("DG-13", "", "unknown"),
    ("DG-14", 0, "ok"),
    ("DG-14", 1, "warning"),
    ("DG-15", {"in_maintenance": 0, "total": 0}, "ok"),
    ("DG-15", {"in_maintenance": 49, "total": 100}, "warning"),
    ("DG-15", {"in_maintenance": 1, "total": 2}, "error"),
    ("DG-16", {"in_maintenance": 0, "total": 5}, "ok"),
    ("DG-16", {"in_maintenance": 1, "total": 5}, "warning"),
    ("DG-16", {"in_maintenance": 5, "total": 5}, "error"),
    ("FAIL-02", "2026-01-01T10:00:00Z", "info"),
    ("FAIL-02", "junk", "unknown"),
    ("FAIL-03", "None", "ok"),
    ("FAIL-03", "Licensing", "warning"),
    ("FAIL-03", "", "unknown"),
    ("HYP-02", {"state": "On", "user": None, "message": ""}, "info"),
    ("HYP-02", {"state": "InMaintenanceMode", "user": "CORP\\a", "message": "x"}, "warning"),
    ("HYP-02", {"state": "Unavailable", "user": None, "message": ""}, "error"),
    ("HYP-03", True, "info"),
    ("HYP-03", False, "error"),
    ("HYP-03", "yes", "unknown"),
    ("HYP-05", "", "info"),
    ("HYP-05", "None", "info"),
    ("HYP-05", "FailedToConnect", "error"),
    ("HYP-08", "", "info"),
    ("HYP-08", 90061, "info"),
    ("HYP-08", "long", "unknown"),
]


@pytest.mark.parametrize(("check", "value", "status"), CASES)
def test_judge(check, value, status):
    assert judged(check, value).status == status


def test_impossible_maintenance_counts_are_not_judged():
    with pytest.raises(ValueError, match="fit together"):  # the catalog turns this into unknown
        judged("DG-15", {"in_maintenance": 2, "total": 0})


def test_double_count_halves_only_the_activation_service():
    las = {"in_use": 50, "quantity": 100, "source": "las"}
    assert judged("LIC-12", las, license_las_counts_double=True).status == "error"
    plain = {**las, "source": "inventory"}
    assert judged("LIC-12", plain, license_las_counts_double=True).status == "info"
    text = judged("LIC-11", {"quantity": 100, "source": "las"}, license_las_counts_double=True).text
    assert text == "100, twice the contracted 50"
    assert "50 contracted" in judged("LIC-26", 100, license_las_counts_double=True).text


def test_a_port_that_is_not_required_does_not_count():
    value = {"80": False, "443": True}
    assert judged("SITE-01", value, controller_port_80_required=False).status == "ok"
    assert "80" in judged("SITE-01", value).text


def test_texts_name_what_is_wrong():
    assert judged("CC-04", {"CitrixB": "Stopped"}).text == "Not running: CitrixB"
    assert judged("DG-11", {"on": True, "user": "CORP\\a", "message": "Patch"}).text == "On, CORP\\a, Patch"
    assert "user not known" in judged("DG-11", {"on": True, "user": None, "message": ""}).text
    assert judged("SITE-09", "PLT").text == "Premium (PLT)"
    assert judged("CAT-09", "XDHyp:\\HostingUnits\\H\\Gold.vm\\Base.snapshot").text == "Gold > Base"
    assert judged("HYP-08", 90061).text == "1 day, 1 hour, 1 minute"
    assert "not an expiry date" in judged("LIC-02", "2025-06-15T00:00:00Z").text
    assert judged("DDC-12", "").text == "Missing"


@pytest.mark.parametrize(
    ("version", "level"),
    [
        ("2603.0.0", "L7_34"), ("2206.1", "L7_34"), ("2203.0.4", "L7_30"), ("2106.0", "L7_30"),
        ("2103.0", "L7_25"), ("2003.0", "L7_25"), ("1912.0.9", "L7_20"), ("1811.1", "L7_20"),
        ("1808.0", "L7_9"), ("7.18.0", "L7_9"), ("7.9.0", "L7_9"), ("7.8.0", "L7_8"), ("7.7.0", "L7_7"),
        ("7.6.300", "L7_6"), ("7.5.0", "L7"), ("5.6.200", "L5"), ("", None), ("4.0", None), ("1801.0", None),
    ],
)  # fmt: skip
def test_agent_level(version, level):
    assert rules.agent_level(version) == level
