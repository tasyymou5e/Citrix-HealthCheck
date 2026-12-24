"""What a report calls a place: times in the zone of the site, and sessions by user and machine."""

from __future__ import annotations

import pytest
from test_reports import both, cells, get, word_text
from test_reports_data import add_profile, add_run, add_trends, real  # noqa: F401
from test_server_kit import kit  # noqa: F401

from app import report

# ruff: noqa: F811

FAILED = "rds02.corp.example|2026-12-23T21:48:00+00:00|CORP\\zed"


def places(kit, run, **query):
    """The Where column of every table, which must be the same in both files."""
    page, file = both(kit, run, **query)
    found = []
    for table in map(cells, file.tables):
        if "Where" in table[0]:
            found += [row[table[0].index("Where")] for row in table[1:]]
    assert found
    for place in found:
        assert place in page.text
    return found


def new_york(kit):
    return kit.site(name="New York", timezone="America/New_York")


def test_times_in_a_place_are_in_the_zone_of_the_site(real):
    rows = [
        ("failures", "FAIL-03", FAILED, "warning", "Refused", "Refused"),
        ("failures", "FAIL-02", FAILED, "info", "2026-12-23 21:48 UTC", "2026-12-23T21:48:00+00:00"),
        ("site", "SITE-15", "vda1|InMaintenanceMode|2026-07-01T02:30:00.1234567Z", "info", "On", {}),
        ("failures", "FAIL-03", "rds03|no user|2026-12-23T21:48:00Z (2)", "info", "Refused", "x"),
    ]
    run = add_run(real, rows, site=new_york(real))
    here = "rds02.corp.example | 2026-12-23 16:48 | CORP\\zed"
    assert set(places(real, run)) == {
        here,
        "vda1 | InMaintenanceMode | 2026-06-30 22:30",
        "rds03 | no user | 2026-12-23 16:48 (2)",
    }
    for kind in ("html", "docx"):
        text = get(real, run, kind).decode() if kind == "html" else word_text(get(real, run, kind))
        assert "21:48" not in text and "T02:30" not in text
    masked = places(real, run, mask_users=True)
    assert any(p.startswith("rds02.corp.example | 2026-12-23 16:48 | User ") for p in masked)


@pytest.mark.parametrize(
    "odd", ["not known", "0001-01-01T00:00:00Z", "2026-13-45T99:00:00Z", "2026-12-23T21", "2026-11-03"]
)
def test_what_is_not_a_time_stays_as_it_is(real, odd):
    run = add_run(
        real, [("failures", "FAIL-03", f"rds02|{odd}|zed", "warning", "Refused", "x")], site=new_york(real)
    )
    assert set(places(real, run)) == {f"rds02 | {odd} | zed"}


def test_a_time_without_a_zone_is_utc(real):
    row = ("failures", "FAIL-03", "rds02|2026-12-23T21:48:00|zed", "warning", "Refused", "x")
    assert set(places(real, add_run(real, [row], site=new_york(real)))) == {"rds02 | 2026-12-23 16:48 | zed"}


# Sessions ----------------------------------------------------------------------
def session(uid, user="", asked="", machine="rds01.corp.example"):
    who = {"user": user, "brokering_user": asked}
    return [
        ("stuck", "STK-14", uid, "error", "Yes", True),
        ("stuck", "STK-10", uid, "info", user or asked or "No user", who),
        ("stuck", "STK-07", uid, "info", machine or "None", machine),
    ]


def test_a_session_is_named_by_its_user_and_machine(real):
    rows = [
        *session("9101", user="CORP\\zed"),
        *session("9102", asked="CORP\\amy"),
        *session("9103", machine=""),
        *session("9104"),
        *session("9105", user="CORP\\zed", machine=""),
        ("stuck", "STK-14", "9106", "unknown", "Not read", None),
        ("stuck", "STK-10", "9106", "unknown", "Not read", None),
        ("stuck", "STK-01", "All sessions", "ok", "None found in 5 sessions", {"sessions_checked": 5}),
    ]
    assert set(places(real, add_run(real, rows))) == {
        "Session 9101 of CORP\\zed on rds01.corp.example",
        "Session 9102 of CORP\\amy on rds01.corp.example",
        "Session 9103",
        "Session 9104 on rds01.corp.example",
        "Session 9105 of CORP\\zed",
        "Session 9106",
        "All sessions",
    }


def test_masking_hides_the_user_of_a_session(real):
    rows = [
        *session("9101", user="CORP\\zed", machine="vda-zed.corp.example"),
        *session("9102", asked="amy@corp.example"),
        ("vda-single", "VDI-02", "vda-amy.corp.example", "ok", "Fine", 1),
        *session("9103", user="CORP\\bo", machine="vda-amy.corp.example"),
    ]
    run = add_run(real, rows)
    found = places(real, run, mask_users=True)
    sessions = {p for p in found if p.startswith("Session")}
    assert len(sessions) == 3 and all(" of User " in p for p in sessions), sessions
    # As everywhere in the report: only the name of a machine that was checked itself stays whole
    assert any(p.startswith("Session 9103") and p.endswith("on vda-amy.corp.example") for p in sessions)
    files = (
        get(real, run, "html", mask_users=True).decode(),
        word_text(get(real, run, "docx", mask_users=True)),
    )
    for text in files:
        assert "zed" not in text.lower() and "bo@" not in text and "CORP\\" not in text
        assert "amy" not in text.lower().replace("vda-amy.corp.example", "")


def test_a_session_of_citrix_cloud_and_its_protocol_details_are_named_too(real):
    code = "0f8fad5b-d9cb-469f-a165-70867728950e"
    rows = [
        *session(code, user="CORP\\zed"),
        ("protocol", "ICA-02", code, "unknown", "No answer", None),
        ("protocol", "ICA-02", "9200", "unknown", "No answer", None),
    ]
    named = f"Session {code} of CORP\\zed on rds01.corp.example"
    found = places(real, add_run(real, rows))
    assert set(found) == {named, "Session 9200"}


def test_a_machine_with_only_a_domain_name_is_not_masked_as_a_user(real):
    run = add_run(real, session("9101", user="CORP\\zed", machine="CORP\\RDS07"))
    assert set(places(real, run)) == {"Session 9101 of CORP\\zed on CORP\\RDS07"}
    (place,) = set(places(real, run, mask_users=True))
    assert place.startswith("Session 9101 of User ") and place.endswith(" on RDS07")


def test_a_repeated_failure_keeps_the_same_masked_user(real):
    rows = [("failures", "FAIL-03", FAILED + more, "warning", "Refused", "x") for more in ("", " (2)")]
    first, second = sorted(set(places(real, add_run(real, rows), mask_users=True)))
    assert " | User " in first and second == f"{first} (2)"


def test_messages_to_a_log_server_keep_the_stored_place(real):
    """Other programs match on it, and a local time without its zone would mislead them."""
    run = add_run(
        real, [*session("9101", user="CORP\\zed"), ("failures", "FAIL-03", FAILED, "error", "x", 1)]
    )
    with real.state.db.connection() as conn:
        found = {r["entity"] for r in report.findings(conn, run, False, 50)["rows"]}
    assert found == {"9101", FAILED.replace("|", " | ")}


def test_the_finding_about_slow_sessions_is_not_called_network(real):
    site = real.site(sampled_hosts=["rds01"], tcp_targets=[{"host": "gw.example", "port": 443}])
    add_trends(real, site, days=2)
    file = both_trends(real, site)
    areas = next(cells(t) for t in file.tables if t.rows[0].cells[0].text == "Area")
    assert [row[0] for row in areas] == ["Area", "Session response", "Logons", "Session hosts"]


def both_trends(kit, site):
    from test_reports import Page, word

    query = {"site_id": site}
    page = Page(kit.client.get("/api/reports/trends.html", params=query).content)
    assert "Session response" in page.text
    return word(kit.client.get("/api/reports/trends.docx", params=query).content)


@pytest.mark.parametrize("masked", [False, True])
def test_a_profile_without_a_known_user_is_in_the_report(real, masked):
    run = add_run(real, [("profiles", "PRO-01", "Profiles", "info", "2 profiles", 2)])
    add_profile(real, run, "odd-folder", None, flags=["incomplete"])
    add_profile(real, run, "ann", "ann")
    page, file = both(real, run, mask_users=masked)
    largest = next(t for t in map(cells, file.tables) if t[0][:2] == ["User", "Folder"])
    row = next(r for r in largest if r[0] == "Not known")
    assert ("odd-folder" in row[1]) is not masked
    assert "Not known" in page.text and ("odd-folder" in page.text) is not masked
