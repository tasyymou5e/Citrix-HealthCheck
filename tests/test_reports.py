"""Run and trend reports in both file formats, and their downloads."""

from __future__ import annotations

import base64
import hashlib
import io
import re
import time
import tracemalloc
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser

import docx
import pytest
from docx.oxml.ns import qn
from test_reports_data import (  # noqa: F401
    PEOPLE,
    ROOT,
    USERS,
    add_profile,
    add_run,
    add_trends,
    real,
    sample_rows,
)
from test_server_kit import kit  # noqa: F401

from app import audit, report
from app.report_docx import to_docx
from app.report_html import to_html
from app.report_mask import Masker
from app.report_model import BarChart, Heading, LineChart, Report, Series, Table, clean, ticks

# ruff: noqa: F811

PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="


class Page(HTMLParser):
    """The text, tables and headings of a page, as a browser would take them apart."""

    def __init__(self, content: bytes) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict]] = []
        self.text = ""
        self.tables: list[int] = []
        self.headings: list[str] = []
        self._inside: list[str] = []
        self.feed(content.decode())

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        self._inside.append(tag)
        if tag == "table":
            self.tables.append(0)
        elif tag == "tr" and "tbody" in self._inside:
            self.tables[-1] += 1
        elif re.fullmatch("h[1-6]", tag):
            self.headings.append("")

    def handle_endtag(self, tag):
        while self._inside and self._inside.pop() != tag:
            pass

    def handle_data(self, data):
        if "style" in self._inside:
            return
        self.text += data + " "
        if any(re.fullmatch("h[1-6]", t) for t in self._inside):
            self.headings[-1] += data


def word(content):
    return docx.Document(io.BytesIO(content))


def word_text(content):
    """All text of all parts of the file, headers and picture descriptions included."""
    with zipfile.ZipFile(io.BytesIO(content)) as packed:
        return " ".join(packed.read(n).decode() for n in packed.namelist() if n.endswith(".xml"))


def get(kit, run, kind="html", **query):
    answer = kit.client.get(f"/api/reports/runs/{run}.{kind}", params=query)
    assert answer.status_code == 200, answer.text
    return answer.content


def both(kit, run, **query):
    return Page(get(kit, run, "html", **query)), word(get(kit, run, "docx", **query))


def cells(table):
    return [[c.text for c in row.cells] for row in table.rows]


# Content ---------------------------------------------------------------------
def test_both_files_hold_the_same(real):
    run = add_run(real, sample_rows(), exclusions=["TEST-*"], excluded_count=3)
    page, file = both(real, run)
    headings = [p.text for p in file.paragraphs if p.style.name.startswith(("Heading", "Title"))]
    assert page.headings == headings
    # Word has the tiles as tables too
    tables = [t for t in file.tables if t.rows[0].cells[0].text != "What" or len(t.columns) != 2]
    shown = [n for n in page.tables]
    assert [len(t.rows) - 1 for t in tables] == [n for n in shown if n != 11]
    text = " ".join(c for t in file.tables for row in cells(t) for c in row)
    for wanted in ("66 of 100", "75%", "TEST-*", "Olga", "CORP\\paul", "4 min 5 s", "WinRM did not answer"):
        assert wanted in page.text and wanted in text, wanted
    assert "1 error and 1 warning were found. 1 value could not be read." in page.text
    assert "3 machines and places left out" in page.text
    assert "RTT slow" in page.text and "150 ms" in page.text
    assert (
        headings.index("Errors (1)") < headings.index("Warnings (1)") < headings.index("Unknown values (1)")
    )
    assert headings.index("Unknown values (1)") < headings.index("Results by group of checks")


@pytest.mark.parametrize(
    ("rows", "status", "said"),
    [
        ([], "failed", "The run failed, so this report is not complete. Nothing was checked."),
        ([("site", "X", "a", "unknown", "No answer", None)], "done_with_unknowns", "Nothing could be read"),
        ([("site", "X", "a", "ok", "Fine", 1)], "done", "No problems were found."),
        ([("site", "X", "a", "not_applicable", "None", 1)], "done", "None of the checks applies here."),
        ([("site", "X", "a", "ok", "Fine", 1)], "cancelled", "The run was cancelled"),
    ],
)
def test_the_overall_result_never_sounds_better_than_it_is(real, rows, status, said):
    page = Page(get(real, add_run(real, rows, status=status)))
    assert said in page.text
    assert ("Not available" in page.text) == (not any(r[3] == "ok" for r in rows))


def test_an_errors_only_report_says_what_it_leaves_out_and_keeps_unknowns(real):
    run = add_run(real, sample_rows())
    add_profile(real, run, "bo", "CORP\\bo")
    page = Page(get(real, run, errors_only=True))
    assert "3 other results left out" in page.text
    assert "WinRM did not answer" in page.text and "Processor at 91%" in page.text
    assert "2 sessions" not in page.text and "Site is reachable" not in page.text


def test_profiles_show_the_largest_and_the_issues(real):
    run = add_run(real, [("profiles", "PRO-01", ROOT, "ok", "Read", 1)])
    for n in range(30):
        add_profile(real, run, f"p{n:02}", f"CORP\\p{n:02}", size=(n + 1) * 1024**3)
    add_profile(real, run, "locked", "CORP\\locked", size=None, flags=["access_denied"], last_write=None)
    page, file = both(real, run)
    assert "The 25 largest of 31 profiles." in page.text
    assert "30.0 GB" in page.text and "Not read" in page.text
    assert "Largest profiles" in [p.text for p in file.paragraphs]


def test_a_removed_site_has_no_trends_but_a_report(real):
    page = Page(get(real, add_run(real, sample_rows()), trend_days=7))
    assert "the site has been removed" in page.text


def test_a_run_report_with_trends(real):
    site = real.site(sampled_hosts=["rds01"], tcp_targets=[{"host": "gw.example", "port": 443}])
    add_trends(real, site, days=2)
    now = datetime.now(UTC)
    run = add_run(real, sample_rows(), site=site, started_at=now, finished_at=now)
    page, file = both(real, run, trend_days=2)
    assert "Trends over 2 days before this run" in page.headings
    assert any(t == "svg" and a.get("role") == "img" for t, a in page.tags)
    assert file.inline_shapes


# Safety ----------------------------------------------------------------------
BAD = "<b>x</b>\x00\x0b\x1f\ud800\ufffe\u202eabc\"'&]]>$x$".encode("utf-8", "surrogatepass").decode(
    "utf-8", "replace"
)


def test_text_from_outside_stays_text(real):
    bad = BAD.replace("\x00", "")  # PostgreSQL has no such character
    run = add_run(real, [("site", "XX", bad, "error", bad, bad)], name=bad, message=bad, operator=bad)
    content = get(real, run)
    assert b"<b>x</b>" not in content and b"\x0b" not in content and "\u202e" not in content.decode()
    page, file = Page(content), word(get(real, run, "docx"))
    assert "<b>x</b>" in page.text
    assert any("<b>x</b>" in c for t in file.tables for row in cells(t) for c in row)
    assert clean("a\x00b\ud800\tc\nd") == "a\ufffdb\ufffd c d"


def test_the_page_loads_nothing_and_its_policy_fits_its_style(real):
    real.client.put("/api/settings/report", json={"logo_png_base64": PNG})
    real.sql(
        "INSERT INTO app_settings (key, value) VALUES ('report', jsonb_build_object('logo_png_base64', %s::text))"
        " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        PNG,
    )
    answer = real.client.get(f"/api/reports/runs/{add_run(real, sample_rows())}.html")
    content = answer.content.decode()
    page = Page(answer.content)
    names = {t for t, _ in page.tags}
    assert not names & {"script", "link", "iframe", "object", "form", "input"}
    for _, attrs in page.tags:
        assert "style" not in attrs and not any(a.startswith("on") for a in attrs)
        assert (attrs.get("src") or "data:").startswith("data:") and (attrs.get("href") or "#").startswith(
            "#"
        )
    assert "url(" not in content and "@import" not in content
    policy = next(a["content"] for t, a in page.tags if a.get("http-equiv") == "Content-Security-Policy")
    style = re.search("<style>(.*?)</style>", content, re.S)[1]
    assert f"'sha256-{base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()}'" in policy
    assert "default-src 'none'" in policy and "unsafe" not in policy
    assert "script-src" not in answer.headers["content-security-policy"]
    assert answer.headers["content-disposition"].startswith(
        'attachment; filename="citrix-health-Main-2026-11-03'
    )
    assert word(get(real, add_run(real), "docx")).inline_shapes  # the logo


def test_sample_data_is_marked_on_every_page(real):
    run = add_run(real, sample_rows(), kind="demo", name="Demo")
    content = get(real, run)
    page, file = Page(content), word(get(real, run, "docx"))
    classes = [a.get("class") for _, a in page.tags]
    assert "sample" in classes and "water" in classes and b'content:"SAMPLE DATA"' in content
    assert "SAMPLE DATA" in file.sections[0].header.paragraphs[0].text
    assert not file.sections[0].different_first_page_header_footer
    plain = add_run(real, sample_rows())
    assert b"SAMPLE DATA" not in get(real, plain) and "SAMPLE DATA" not in word_text(get(real, plain, "docx"))


# Word ------------------------------------------------------------------------
def test_word_tables_and_pictures(real):
    site = real.site(sampled_hosts=["rds01"], tcp_targets=[{"host": "gw.example", "port": 443}])
    add_trends(real, site, days=2)
    answer = real.client.get("/api/reports/trends.docx", params={"site_id": site, "compare": True})
    assert answer.status_code == 200, answer.text
    file = word(answer.content)
    for table in file.tables:
        head, *rest = table._tbl.tr_lst
        assert head.trPr.find(qn("w:tblHeader")) is not None
        assert all(r.trPr.find(qn("w:tblHeader")) is None for r in rest) and rest
    assert file.inline_shapes
    for shape in file.inline_shapes:
        assert len(shape._inline.docPr.get("descr")) > 20
    ids = re.findall(r'<wp:docPr id="(\d+)"', word_text(answer.content))
    assert len(ids) == len(set(ids)) > 4
    assert file.core_properties.author == "Citrix health"


# User names --------------------------------------------------------------------
def masked_run(kit):
    ann, bo, dee, oy = USERS
    rows = [
        ("network", "NET-01", f"vda1|{ann}|7", "warning", "RTT 300 ms", {"user": ann}),
        ("network", "NET-02", f"vda1|{bo}|8", "ok", "RTT 30 ms", None),
        ("network", "NET-03", f"vda1|{dee}|9", "unknown", f"No reading for {dee}", None),
        ("logons", "LOG-11", oy, "info", "Median 30 s", None),
        ("failures", "FAIL-01", f"vda1|2026-11-03|{ann}", "error", "Refused", None),
        ("failures", "FAIL-04", "vda1|2026-11-03|zed", "info", "CORP\\zed", "CORP\\zed"),
        ("profiles", "PRO-08", bo, "warning", "Two engines", None),
        ("profiles", "PRO-09", f"{ann}|{ROOT}\\ann.berg_S-1-5-21-1-2-3-1001", "warning", "Cache", None),
        ("profiles", "PRO-02", ROOT, "error", "Cannot read C:\\Users\\Øystein\\x and dee@corp.example", None),
        ("vda-multi", "RDS-54", "vda1", "info", "Ann.Berg, bo", [ann, bo]),
        ("vda-single", "VDI-43", "VDA-BO-01", "info", "VDA-BO-01 is used by DEE", [dee]),
    ]
    run = add_run(kit, rows, message=f"Asked by {bo}", exclusions=["ann.berg*"])
    add_profile(kit, run, "ann.berg_S-1-5-21-1-2-3-1001", ann)
    add_profile(kit, run, "CORP.oystein.old", oy, largest_folder="C\\Users\\bo\\AppData")
    add_profile(kit, run, "bo", bo, flags=["access_denied"], size=None)
    return run


def test_no_user_name_is_left_when_masked(real):
    run = masked_run(real)
    files = [
        get(real, run, "html", mask_users=True).decode(),
        word_text(get(real, run, "docx", mask_users=True)),
    ]
    for text in files:
        low = text.lower().replace("vda-bo-01", "")
        for name in (*PEOPLE, "s-1-5-21", "oystein"):
            found = re.search(rf"(?<![a-z]){re.escape(name)}(?![a-z])", low)
            assert not found, (name, low[max(0, found.start() - 80) : found.end() + 40])
        assert "vda-bo-01" in text.lower() and "User names are replaced" in text
    whole = get(real, run).decode()
    assert "ann.berg" in whole and "Olga" in whole


def test_the_same_person_has_the_same_number(real):
    table = Page(get(real, masked_run(real), mask_users=True))
    assert len(set(re.findall(r"User \d+", table.text))) == 7


def test_the_mask_setting_is_the_default(real):
    run = masked_run(real)
    real.sql("""INSERT INTO app_settings (key, value) VALUES ('report', '{"mask_users": true}')""")
    assert b"ann.berg" not in get(real, run)
    assert b"ann.berg" in get(real, run, mask_users=False)
    assert [e["detail"]["mask_users"] for e in real.events("report.downloaded")] == [True, False]


def test_masking_text():
    mask = Masker({"CORP\\bo", "ann"}, "salt", machines={"vda1", "PC-ANN-01"})
    ann, bo = mask.name("ann"), mask.name("bo@corp.example")
    assert {ann, bo} == {"User 1", "User 2"}
    assert mask.text("CORP\\vda1 and CORP\\eve") == "CORP\\vda1 and a user"
    assert mask.text("annex, Ann, bob") == f"annex, {ann}, bob"
    assert mask.text("PC-ANN-01 or ann-old") == f"PC-ANN-01 or {ann}-old"
    assert mask.text("\\\\pc-ann-01.corp\\x-ann") == f"\\\\pc-ann-01.corp\\x-{ann}"
    assert mask.name("Unknown user") == "Unknown user" and mask.name("eve") == "a user"
    assert Masker({"ann"}, "", on=False).text("ann") == "ann"


# Large sites -------------------------------------------------------------------
def test_five_thousand_machines(real):
    checks = [c for c in report.catalog.checks() if c.startswith("VDI-")][:20]
    states = ("error", "warning", "unknown", "ok", "ok", "info")
    rows = [
        ("vda-single", check, f"vda{n:04}.corp.example", states[(n + i) % 6], f"Value {n}", n)
        for n in range(5000)
        for i, check in enumerate(checks)
    ]
    run = add_run(real, rows)
    with real.state.db.connection() as conn:
        start = time.monotonic()
        made = report.build(conn, report.ReportSpec(run_id=run, mask_users=True))
        page, file = to_html(made), to_docx(made)
        assert time.monotonic() - start < 30
        tracemalloc.start()
        to_docx(report.build(conn, report.ReportSpec(run_id=run)))
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
    assert peak < 400 * 1024**2
    assert len(page) < 8_000_000 and len(file) < 4_000_000
    text = Page(page).text
    total = sum(1 for r in rows if r[3] == "error")
    assert f"Shortened: 2,000 of {total:,} errors are shown, at most 100 for each check." in text
    assert "Shortened: 6,000 of 100,000 results are shown, at most 300 for each check." in text
    assert "counts for each check" in text


@pytest.mark.parametrize(
    ("counts", "most", "cap"),
    [([], 5, 0), ([2, 3], 5, 3), ([10, 1], 5, 4), ([9, 9, 9], 2, 1), ([100, 100], 100, 50)],
)
def test_every_check_gets_a_fair_part(counts, most, cap):
    assert report.fair_cap(counts, most) == cap


# Drawing -------------------------------------------------------------------------
def test_charts_with_gaps_single_points_and_odd_names():
    times = tuple(datetime(2026, 1, 1, h, tzinfo=UTC) for h in range(6))
    line = LineChart(
        "A $x$ <b>", "About", times, (Series("P$50$", (1, None, 3, 4, None, 0)),), "ms", ("Limit", 9)
    )
    bars = BarChart("Bars", "About", ("a" * 60, "$b$"), (Series("P", (None, 0)), Series("Q", (0.001, 20000))))
    one = LineChart("One", "About", times[:1], (Series("P", (5,)),))
    table = Table("T", ("A", "B"), [("1", "2")], (50, 50), frozenset({1}))
    made = Report("T", "S", False, "now", "f", [Heading("H"), line, bars, one, table])
    page = Page(to_html(made))
    drawn = [t for t, _ in page.tags]
    assert drawn.count("polyline") == 1 and drawn.count("circle") == 3
    assert "Not read" in page.text and "20.0 s" in page.text
    assert len(word(to_docx(made)).inline_shapes) == 3


@pytest.mark.parametrize("top", [0, 0.003, 0.4, 1, 7, 99, 150, 12345, 9e6])
def test_scales_reach_the_highest_value(top):
    marks = ticks(top)
    assert marks[0] == 0 and marks[-1] >= top and 2 <= len(marks) <= 6


# Downloads -----------------------------------------------------------------------
def test_every_download_is_recorded_with_its_checksum(real):
    run = add_run(real, sample_rows())
    for kind in ("html", "docx"):
        content = get(real, run, kind)
        entry = real.events("report.downloaded")[-1]
        assert entry["detail"]["sha256"] == hashlib.sha256(content).hexdigest()
        assert entry["detail"]["run_id"] == str(run) and entry["detail"]["format"] == kind


def test_no_file_when_the_entry_cannot_be_saved(real, monkeypatch):
    run = add_run(real, sample_rows())

    def broken(*_args, **_more):
        raise ValueError("no entry")

    monkeypatch.setattr(audit, "record", broken)
    answer = real.client.get(f"/api/reports/runs/{run}.html")
    assert answer.status_code == 500 and b"<html" not in answer.content


def test_wrong_requests(real):
    ask = real.client.get
    assert ask(f"/api/reports/runs/{uuid.uuid4()}.html").status_code == 404
    busy = add_run(real, status="running", finished_at=None)
    assert ask(f"/api/reports/runs/{busy}.html").status_code == 409
    assert ask(f"/api/reports/runs/{busy}.pdf").status_code == 422
    assert ask("/api/reports/trends.html", params={"site_id": 999}).status_code == 404
    wrong = {"site_id": real.site(), "start": "2026-02-02T00:00:00Z", "end": "2026-02-01T00:00:00Z"}
    assert ask("/api/reports/trends.html", params=wrong).status_code == 400
    assert not real.events("report.downloaded")


def test_the_trend_report(real):
    site = real.site(sampled_hosts=["rds01"], tcp_targets=[{"host": "gw.example", "port": 443}])
    add_trends(real, site, days=4)
    query = {"site_id": site, "compare": True}
    page = Page(real.client.get("/api/reports/trends.html", params=query).content)
    file = word(real.client.get("/api/reports/trends.docx", params=query).content)
    wanted = ["Coverage", "Verdict", "Network", "Logons", "Session hosts", "Connection probes"]
    wanted += ["Failed connections", "Worst places", "Compared with the period before"]
    assert page.headings[1:10] == wanted
    assert page.headings == [p.text for p in file.paragraphs if p.style.name.startswith(("Heading", "Title"))]
    assert sum(t == "figure" for t, _ in page.tags) == len(file.inline_shapes)
    assert "user0" not in page.text and "Limit" in page.text


def test_the_period_before(real):
    site = real.site(sampled_hosts=["rds01"], tcp_targets=[{"host": "gw.example", "port": 443}])
    add_trends(real, site, days=4)
    query = {"site_id": site, "compare": True}
    alone = Page(real.client.get("/api/reports/trends.html", params=query).content).text
    assert "the period before has no readings" in alone and "both periods" not in alone.replace(
        "no chart of both periods", ""
    )
    end = datetime.now(UTC)
    query |= {"start": (end - timedelta(days=1)).isoformat(), "end": end.isoformat()}
    both = Page(real.client.get("/api/reports/trends.html", params=query).content).text
    assert "ICA round trip, both periods" in both and "the period before has no readings" not in both


def test_a_trend_report_without_any_data_claims_nothing(real):
    page = Page(real.client.get("/api/reports/trends.html", params={"site_id": real.site()}).content)
    assert "No session readings were collected" in page.text and "No logons were collected" in page.text
    assert "their number is not known" in page.text and "0 connections failed" not in page.text
    assert "figure" not in [t for t, _ in page.tags]
