"""Every PVS judge, with each status it can give."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.packs.pvs import CHECKS, PACKS

BY_ID = {c.id: c for c in CHECKS}
GB = 1024**3
FACT_ONLY = {
    "PVF-01": "Farm",
    "PVF-02": "sql1",
    "PVF-03": "pvsdb",
    "PVF-04": False,
    "PVF-05": "lic1",
    "PVS-01": "pvs1",
    "PVD-01": "W11",
    "PVD-02": "Site",
    "PVD-03": "Store",
    "PVD-04": "W11.1.avhdx",
    "PVD-05": 0,
    "PVD-06": "2026-01-01",
    "PVT-01": "T1",
    "PVT-02": "Desktops",
    "PVT-05": {"retries": 5000, "ram_cache_percent": 99},
    "PVT-06": "W11.vhdx",
    "PVT-07": "W11.vhdx",
    "PVT-08": 3,
    "PVT-09": "pvs1",
    "PVT-10": 31,
    "PVT-11": "7.41",
    "PVT-12": 10 * GB,
    "PVT-13": True,
    "PVT-17": GB,
    "PVT-18": GB,
    "PVT-20": 0,
    "PVT-21": {"included": True, "devices": 3},
}


def judge(check: str, value, **thresholds):
    one = BY_ID[check]
    return one.judge(value, {**one.thresholds, **thresholds})


def test_every_id_is_defined_once_and_sits_in_one_pack():
    wanted = {"OUT-03"}
    for group, last in (("PVF", 5), ("PVS", 10), ("PVD", 10), ("PVT", 21)):
        wanted |= {f"{group}-{n:02}" for n in range(1, last + 1)}
    assert sorted(c.id for c in CHECKS) == sorted(wanted)
    assert sorted(c for p in PACKS for c in p.checks) == sorted(wanted)
    assert [p.id for p in PACKS] == ["pvs-farm", "pvs-servers", "pvs-vdisks", "pvs-targets"]


def test_ids_match_the_written_check_list():
    path = Path(__file__).parents[1] / "docs/check-list.md"
    listed = re.findall(r"^\| (PV[FSDT]-\d+|OUT-03) \|", path.read_text("utf-8"), re.MULTILINE)
    assert sorted(listed) == sorted(BY_ID)


@pytest.mark.parametrize("one", CHECKS, ids=lambda c: c.id)
def test_every_check_needs_pvs_fits_both_kinds_and_says_its_shape(one):
    assert one.needs_pvs and one.kinds == {"onprem", "cloud"}
    assert one.value_doc and one.title


@pytest.mark.parametrize("check", FACT_ONLY)
def test_facts_are_information_and_never_green(check):
    verdict = judge(check, FACT_ONLY[check])
    assert verdict.status == "info" and verdict.text


CASES = [
    ("OUT-03", {"available_on": ["a"], "missing_on": ["b"]}, "ok"),
    ("OUT-03", {"available_on": [], "missing_on": ["b"]}, "error"),
    ("OUT-03", {"available_on": [], "missing_on": []}, "unknown"),
    ("PVS-02", "Success", "ok"),
    ("PVS-02", "TimedOut", "unknown"),
    ("PVT-03", "Success", "ok"),
    ("PVT-03", "TimedOut", "unknown"),
    *[(f"PVS-{n}", v, s) for n in ("03", "04", "05") for v, s in (("Running", "ok"), ("Stopped", "error"))],
    ("PVS-05", "Not installed", "error"),
    ("PVS-06", 74.4, "ok"),
    ("PVS-06", 74.6, "warning"),
    ("PVS-06", 84.4, "warning"),
    ("PVS-06", 85, "error"),
    ("PVS-06", "Err", "unknown"),
    ("PVS-07", 74.99, "ok"),
    ("PVS-07", 75, "warning"),
    ("PVS-07", 85, "error"),
    ("PVS-07", "Err", "unknown"),
    ("PVS-08", 15, "ok"),
    ("PVS-08", 14.99, "warning"),
    ("PVS-08", 5, "warning"),
    ("PVS-08", 4.99, "error"),
    ("PVS-08", 0, "error"),
    ("PVS-08", "Err", "unknown"),
    ("PVS-09", 1, "ok"),
    ("PVS-09", 0, "error"),
    ("PVS-09", 2, "error"),
    ("PVS-09", "up", "unknown"),
    ("PVS-10", 1, "ok"),
    ("PVS-10", 0, "warning"),
    ("PVS-10", "x", "unknown"),
    (
        "PVD-07",
        [{"version": 0, "good": False}, {"version": 1, "good": True}, {"version": 2, "good": True}],
        "error",
    ),
    ("PVD-07", [{"version": 0, "good": None}, {"version": 1, "good": True}], "unknown"),
    ("PVD-07", [{"version": 0, "good": None}, {"version": 1, "good": False}], "error"),
    ("PVD-07", [{"version": 0, "good": True}], "ok"),
    ("PVD-07", [], "unknown"),
    *[("PVD-08", n, "ok") for n in (9, 4, 12)],
    ("PVD-08", 3, "warning"),
    *[("PVD-08", n, "error") for n in (0, 8, 1, 7, 10, 11)],
    ("PVD-08", 42, "unknown"),
    ("PVD-08", False, "unknown"),
    ("PVD-09", 0, "ok"),
    ("PVD-09", 1, "ok"),
    ("PVD-09", 2, "warning"),
    ("PVD-09", 7, "unknown"),
    ("PVD-09", "x", "unknown"),
    ("PVD-10", "", "ok"),
    ("PVD-10", "pvs1", "error"),
    ("PVD-10", 5, "unknown"),
    ("PVT-04", 0, "info"),
    ("PVT-04", 100, "info"),
    ("PVT-04", 101, "warning"),
    ("PVT-04", 1000, "warning"),
    ("PVT-04", 1001, "error"),
    ("PVT-04", "3,45", "unknown"),
    ("PVT-12", "10", "unknown"),
    ("PVT-13", False, "unknown"),
    *[("PVT-14", n, "info") for n in (3, 4, 9, 12)],
    *[("PVT-14", n, "warning") for n in (0, 1, 42)],
    ("PVT-14", "9", "unknown"),
    *[
        (check, size, status)
        for check in ("PVT-15", "PVT-16")
        for size, status in (
            (0, "ok"),
            (5 * GB - 1, "ok"),
            (5 * GB, "warning"),
            (8 * GB - 1, "warning"),
            (8 * GB, "error"),
            (20 * GB, "error"),
            ("9 GB", "unknown"),
        )
    ],
    ("PVT-17", "1", "unknown"),
    ("PVT-18", "1", "unknown"),
    ("PVT-19", "W11.vhdx", "not_applicable"),
]


@pytest.mark.parametrize(("check", "value", "status"), CASES)
def test_status(check, value, status):
    assert judge(check, value).status == status


def test_unlisted_numbers_are_shown():
    assert "42" in judge("PVD-08", 42).text
    assert "7" in judge("PVD-09", 7).text


def test_replication_names_the_bad_version():
    text = judge("PVD-07", [{"version": 4, "good": False}, {"version": 5, "good": True}]).text
    assert "4" in text and "5" not in text


def test_fixed_server_is_named():
    assert "pvs9" in judge("PVD-10", "pvs9").text


def test_retries_and_ram_cache_are_separate_numbers():
    assert judge("PVT-05", {"retries": 3, "ram_cache_percent": 45}).text == "Retries: 3; RAM cache used: 45%"
    assert judge("PVT-05", {"retries": 3, "ram_cache_percent": None}).text == "Retries: 3"


def test_blank_farm_setting_is_not_shown_as_an_empty_cell():
    assert judge("PVF-05", "").text == "Not set"


@pytest.mark.parametrize(
    ("used", "wanted", "status"),
    [("W11.vhdx", "w11", "ok"), ("W11.3.avhdx", "W11*", "ok"), ("W10.vhdx", "W11", "info")],
)
def test_default_vdisk(used, wanted, status):
    assert judge("PVT-19", used, pvs_default_vdisk=wanted).status == status


@pytest.mark.parametrize(
    ("check", "value", "limits", "status"),
    [
        ("PVS-06", 50, {"pvs_server_cpu_warning_percent": 40}, "warning"),
        ("PVS-07", 50, {"pvs_server_memory_error_percent": 50}, "error"),
        ("PVS-08", 18, {"pvs_server_disk_free_warning_percent": 20}, "warning"),
        ("PVS-10", 4, {"pvs_server_min_devices": 5}, "warning"),
        ("PVT-04", 16, {"pvs_retries_warning_above": 15}, "warning"),
        ("PVT-15", 5 * GB, {"pvs_target_cache_max_gb": 40}, "ok"),
        ("PVT-16", 5 * GB, {"pvs_target_cache_max_gb": 0}, "unknown"),
    ],
)
def test_site_limits_change_the_result(check, value, limits, status):
    assert judge(check, value, **limits).status == status
