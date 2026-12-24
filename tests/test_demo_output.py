"""The sample report agrees with itself: what it says about its own run is read from that run."""

from __future__ import annotations

import re
import sys

import psycopg
import pytest
from psycopg.rows import dict_row
from test_reports import Page, cells, get, word
from test_reports_data import real  # noqa: F401
from test_server_kit import kit  # noqa: F401

import app
from app import catalog, demo, demo_site, settings
from app.context import Context
from app.models import Site
from app.packs import output
from tests.conftest import ListSink

# ruff: noqa: F811


@pytest.fixture
def sample(real, monkeypatch):
    """The kit with the real sample data instead of its fake."""
    monkeypatch.setitem(sys.modules, "app.demo", demo)
    monkeypatch.setattr(app, "demo", demo)
    monkeypatch.setattr(demo, "seed_trends", lambda *_: None)  # slow, and not needed here
    url = real.settings.database_url
    monkeypatch.setattr(output, "connect", lambda: psycopg.connect(url, row_factory=dict_row))
    return real


def own(kit, run):
    rows = kit.sql(
        "SELECT check_id, status, text, value FROM results WHERE run_id = %s AND pack = 'output'", run["id"]
    )
    return {r["check_id"]: r for r in rows}


def everything(kit, **more):
    site = kit.site("demo", **more)
    packs = catalog.packs_for(Site(site, "Main", "demo", {}, {}))
    return kit.run(site, tuple(p.id for p in packs), windows=None)


def test_the_score_in_the_results_is_the_score_at_the_top(sample):
    run = everything(sample)
    found = own(sample, run)
    score = found["OUT-01"]["value"]["score"]
    page, file = Page(get(sample, run["id"])), word(get(sample, run["id"], "docx"))
    assert re.search(r"Health score\s+(\d+) of 100", page.text)[1] == str(score)
    said = " ".join(c for t in file.tables for row in cells(t) for c in row)
    assert f"{score} of 100" in said
    # No other score anywhere in either file
    for text in (page.text, said):
        assert set(re.findall(r"(\d+) of 100\b", text)) == {str(score)}
        assert set(re.findall(r"Health score: (\d+)", text)) == {str(score)}
    assert found["OUT-07"]["value"]["health_score"] == score


def test_the_other_numbers_come_from_the_run_too(sample):
    run = everything(sample)
    found = own(sample, run)
    rows = sample.sql("SELECT status FROM results WHERE run_id = %s AND pack <> 'output'", run["id"])
    listed = sum(r["status"] in output.LISTED for r in rows)
    assert found["OUT-05"]["value"] == {"listed": listed, "total": len(rows)}
    assert found["OUT-01"]["value"]["errors"] == sum(r["status"] == "error" for r in rows)
    saved = sample.sql("SELECT started_at, finished_at FROM runs WHERE id = %s", run["id"])[0]
    took = (saved["finished_at"] - saved["started_at"]).total_seconds()
    assert found["OUT-02"]["value"]["started"] == saved["started_at"].astimezone(demo_site.UTC).isoformat()
    assert 0 <= found["OUT-02"]["value"]["seconds"] <= took + 1
    assert found["OUT-04"]["text"] == "Nothing is left out"
    assert "Not read" not in found["OUT-07"]["text"]


def test_the_settings_of_the_sample_site_are_used(sample):
    limits = {"vda_uptime_warning_days": 21, "stuck_session_hours": 5, "pvs_retries_warning_above": 40}
    run = everything(sample, exclusions=["SAMPLE-VDI-W0*"], thresholds=limits)
    found = own(sample, run)
    assert found["OUT-04"]["value"] == ["SAMPLE-VDI-W0*"]
    assert found["OUT-07"]["value"]["uptime_limit_days"] == 21
    assert found["OUT-07"]["value"]["disconnected_limit_hours"] == 5
    assert found["OUT-11"]["value"] == 40


def test_a_run_of_this_group_alone_claims_no_score(sample):
    run = sample.run(sample.site("demo"), ("output",), windows=None)
    found = own(sample, run)
    assert found["OUT-01"]["status"] == "unknown" and found["OUT-01"]["value"]["score"] is None
    assert "Not read in this run: Database" in found["OUT-07"]["text"]


def test_without_a_database_the_values_are_unknown(monkeypatch):
    def broken():
        raise settings.ConfigurationError("a secret path")

    monkeypatch.setattr(output, "connect", broken)
    sink = ListSink()
    site = Site(7, "Sample hospital", "demo", {}, {})
    demo.READERS["output"](Context(site, sink, None, None, None), demo_site.Hospital(site))
    unread = {o.check: o.reason for o in sink.observations if o.read == "failed"}
    assert set(unread) == {"OUT-01", "OUT-02", "OUT-05", "OUT-07"}
    assert all("secret" not in reason for reason in unread.values())
