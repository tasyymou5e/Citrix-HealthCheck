"""Trend storage, summaries, purge and the figures behind the Trends page, against PostgreSQL."""

from __future__ import annotations

import math
import time
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app import db, trends
from app.models import Site

KEY = b"k" * 32
NOW = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
CONFIG = {"sampled_hosts": ["srv1"], "tcp_targets": [{"host": "gw", "port": 443}]}


@pytest.fixture
def conn(database_url):
    db.migrate(database_url, None, None)
    with psycopg.connect(database_url, row_factory=dict_row) as one:
        yield one


def make_site(conn, thresholds=None, **config) -> Site:
    config = CONFIG | config
    row = conn.execute(
        "INSERT INTO sites (name, kind, config, thresholds) VALUES (%s, 'onprem', %s, %s) RETURNING id",
        (f"Site {config}", Jsonb(config), Jsonb(thresholds or {})),
    ).fetchone()
    return Site(row["id"], "Site", "onprem", config, thresholds or {})


def covered(conn, site, start, end, sources=tuple(trends.TABLES), status="ok", error=None):
    """Collections every 5 minutes would be slow to insert; hourly ones with a 60 minute schedule do."""
    if not conn.execute("SELECT 1 FROM schedules WHERE site_id = %s", (site.id,)).fetchone():
        conn.execute(
            "INSERT INTO schedules (site_id, kind, every_minutes) VALUES (%s, 'collection', 60)", (site.id,)
        )
    for source in sources:
        conn.execute(
            "INSERT INTO collections (site_id, source, window_start, window_end, status, error) "
            "SELECT %s, %s, h, h + interval '1 hour', %s, %s "
            "FROM generate_series(%s::timestamptz, %s::timestamptz - interval '1 hour', '1 hour') h",
            (site.id, source, status, error, start, end),
        )


def latency(at, rtt, one_way, n=0, **more):
    return {
        "session_key": f"s{n}",
        "at": at,
        "rtt_ms": rtt,
        "latency_ms": one_way,
        "user": "CORP\\JDoe",
        "machine": "vda1",
        "delivery_group": "Desktops",
        "client_address": "10.4.7.99",
    } | more


def logon(at, total, n=0, phases=None, **more):
    return {
        "logon_key": f"l{n}",
        "at": at,
        "total_ms": total,
        "phases": phases or {},
        "user": "CORP\\JDoe",
        "machine": "vda1",
        "delivery_group": "Desktops",
        "client_address": "10.4.7.99",
    } | more


def spread(start, end, count):
    return [start + (end - start) * i / count for i in range(count)]


# Rules ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rtt", "one_way", "cause"),
    [
        (200, 5, "host"),
        (200, 60, "network"),
        (200, 25, "mixed"),
        (200, 40, "network"),
        (200, 15, "mixed"),
        (200, None, "unknown"),
        (200, 0, "unknown"),
        (200, 64000, "unknown"),
        (90, 5, "ok"),
        (149, 60, "ok"),
        (150, 60, "network"),
        (None, 5, "unknown"),
    ],
)
def test_classify_session_in_python_and_sql(conn, rtt, one_way, cause):
    assert trends.classify_session(rtt, one_way) == cause
    site = make_site(conn)
    trends.store(conn, site, "session_latency", [latency(NOW - HOUR, rtt, one_way)], KEY)
    causes = trends.summarize(conn, site, NOW - DAY, NOW)["network"]["causes"]
    expected = {"network": 0, "host": 0, "mixed": 0, "unknown": 0}
    if cause != "ok" and rtt is not None:
        expected[cause] = 1
    assert causes == expected


def test_percentile_matches_postgres(conn):
    values = [3.0, 9.0, 1.0, 20.0, 7.5]
    row = conn.execute(
        "SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY v) AS p FROM unnest(%s::float8[]) v", (values,)
    ).fetchone()
    assert trends.percentile(values, 0.95) == pytest.approx(row["p"])
    assert trends.percentile([], 0.5) is None


def test_names_and_addresses_are_hidden():
    same = {trends.privacy_hash(n, KEY) for n in ("CORP\\JDoe", "jdoe", "JDOE@corp.example")}
    assert len(same) == 1
    assert trends.privacy_hash("jdoe", b"other") not in same
    assert trends.privacy_hash("", KEY) is None
    assert trends.mask_address("10.4.7.99") == "10.4.7.0/24"
    assert trends.mask_address("::ffff:10.4.7.99") == "10.4.7.0/24"
    assert trends.mask_address("2001:db8:1:2:3::4") == "2001:db8:1:2::/64"
    assert trends.mask_address("my-laptop") is None


# Storage -------------------------------------------------------------------


def test_storing_twice_adds_nothing_and_keeps_no_name(conn):
    site = make_site(conn)
    rows = [latency(NOW, 100, 10)]
    assert trends.store(conn, site, "session_latency", rows, KEY) == 1
    assert trends.store(conn, site, "session_latency", rows, KEY) == 0
    assert trends.store(conn, site, "logon", [logon(NOW, 9000)], KEY) == 1
    assert trends.store(conn, site, "logon", [logon(NOW, 9000)], KEY) == 0
    text = str(conn.execute("SELECT * FROM session_latency").fetchall())
    text += str(conn.execute("SELECT * FROM logons").fetchall())
    assert "doe" not in text.lower()
    assert "10.4.7.99" not in text
    assert "10.4.7.0/24" in text


def test_store_keeps_unread_as_null_and_refuses_no_time(conn):
    site = make_site(conn)
    trends.store(conn, site, "session_latency", [latency("2026-01-02T03:04:05Z", None, float("nan"))], KEY)
    row = conn.execute("SELECT * FROM session_latency").fetchone()
    assert (row["rtt_ms"], row["latency_ms"]) == (None, None)
    assert row["at"] == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    with pytest.raises(ValueError, match="time"):
        trends.store(conn, site, "session_latency", [latency(None, 1, 1)], KEY)
    with pytest.raises(ValueError, match="session_key"):
        trends.store(conn, site, "session_latency", [latency(NOW, 1, 1, session_key="")], KEY)


def snapshot(conn):
    return conn.execute("SELECT * FROM trend_hourly ORDER BY site_id, metric, dimension, hour").fetchall()


def test_rollup_is_repeatable_and_picks_up_late_readings(conn):
    site = make_site(conn)
    at = NOW - 5 * DAY
    covered(conn, site, at - HOUR, NOW)
    trends.store(conn, site, "session_latency", [latency(at, 100, 10), latency(at, 300, 10, 1)], KEY)
    trends.rollup(conn, NOW)
    first = snapshot(conn)
    trends.rollup(conn, NOW)
    assert snapshot(conn) == first
    row = next(r for r in first if r["metric"] == "latency.rtt" and r["dimension"] == "")
    assert (row["count"], row["p50"], row["hour"]) == (2, 200, at)
    trends.store(conn, site, "session_latency", [latency(at, 500, 10, 2)], KEY)
    trends.rollup(conn, NOW)
    row = next(r for r in snapshot(conn) if r["metric"] == "latency.rtt" and r["dimension"] == "")
    assert (row["count"], row["p50"]) == (3, 300)


def test_rollup_leaves_the_running_hour(conn):
    site = make_site(conn)
    trends.store(conn, site, "session_latency", [latency(NOW + timedelta(minutes=5), 100, 10)], KEY)
    trends.rollup(conn, NOW)
    assert snapshot(conn) == []


def test_purge_keeps_hours_that_are_not_summarised(conn):
    site = make_site(conn)
    old, older, recent = NOW - 40 * DAY, NOW - 41 * DAY, NOW - DAY
    trends.store(conn, site, "session_latency", [latency(old, 100, 10)], KEY)
    trends.store(conn, site, "session_latency", [latency(recent, 100, 10)], KEY)
    trends.rollup(conn, NOW)
    trends.store(conn, site, "session_latency", [latency(older, 100, 10)], KEY)
    trends.purge(conn, 30, 13)
    left = {r["at"] for r in conn.execute("SELECT at FROM session_latency").fetchall()}
    assert left == {older, recent}
    trends.rollup(conn, NOW)
    trends.purge(conn, 30, 13)
    left = {r["at"] for r in conn.execute("SELECT at FROM session_latency").fetchall()}
    assert left == {recent}
    summary = trends.summarize(conn, site, NOW - 60 * DAY, NOW)
    assert summary["network"]["count"] == 3
    assert summary["by_user"] == []
    assert "detailed data" in summary["by_user_note"]


def test_purge_removes_old_summaries(conn):
    site = make_site(conn)
    trends.store(conn, site, "session_latency", [latency(NOW - 500 * DAY, 100, 10)], KEY)
    trends.rollup(conn, NOW)
    trends.purge(conn, 30, 13)
    assert snapshot(conn) == []


# Classification of trends --------------------------------------------------


def fill(conn, site, start, end, count, rtt, one_way, first=0):
    rows = [latency(at, rtt, one_way, first + i) for i, at in enumerate(spread(start, end, count))]
    trends.store(conn, site, "session_latency", rows, KEY)


@pytest.mark.parametrize("days", [1, 7])
@pytest.mark.parametrize(
    ("one_way", "status", "cause", "word"),
    [
        (60, "problem", "network", "network is the main cause"),
        (5, "problem", "host", "session hosts"),
        (25, "problem", "mixed", "more than one cause"),
        (0, "unknown", "unknown", "unknown"),
    ],
)
def test_network_finding(conn, days, one_way, status, cause, word):
    site = make_site(conn)
    start = NOW - days * DAY
    covered(conn, site, start, NOW)
    fill(conn, site, start, NOW, 100, 60, 10)
    fill(conn, site, start, NOW, 40, 200, one_way, 100)
    summary = trends.summarize(conn, site, start, NOW)
    finding = summary["findings"]["network"]
    assert (finding["status"], finding["cause"], finding["samples"]) == (status, cause, 140)
    assert word in finding["text"]
    assert "140 readings, 40 of them slow" in finding["reason"]
    assert "suggests" in finding["text"] or status == "unknown"
    assert summary["detail"] == ("readings" if days == 1 else "hourly")
    # Unusable latency is left out of the percentiles, not read as zero.
    assert summary["network"]["latency"]["count"] == (100 if one_way == 0 else 140)
    assert summary["network"]["latency"]["p50"] == pytest.approx(20, rel=0.03)


def test_a_split_cause_is_mixed(conn):
    site = make_site(conn)
    covered(conn, site, NOW - DAY, NOW)
    fill(conn, site, NOW - DAY, NOW, 30, 200, 60)
    fill(conn, site, NOW - DAY, NOW, 30, 200, 5, 30)
    assert trends.summarize(conn, site, NOW - DAY, NOW)["findings"]["network"]["cause"] == "mixed"


def test_few_slow_readings_give_no_verdict(conn):
    site = make_site(conn)
    covered(conn, site, NOW - DAY, NOW)
    fill(conn, site, NOW - DAY, NOW, 100, 60, 10)
    fill(conn, site, NOW - DAY, NOW, 29, 200, 60, 100)
    finding = trends.summarize(conn, site, NOW - DAY, NOW)["findings"]["network"]
    assert (finding["status"], finding["text"]) == ("not_enough_data", "Not enough data")
    assert "At least 30 slow readings" in finding["reason"]


@pytest.mark.parametrize("slow", [0, 5, 29, 40])
def test_mostly_fast_readings_are_within_the_limit(conn, slow):
    site = make_site(conn)
    covered(conn, site, NOW - DAY, NOW)
    fill(conn, site, NOW - DAY, NOW, 1500, 60, 10)
    if slow:
        fill(conn, site, NOW - DAY, NOW, slow, 200, 60, 1500)
    finding = trends.summarize(conn, site, NOW - DAY, NOW)["findings"]["network"]
    # Enough slow readings still name a cause.
    assert finding["status"] == ("problem" if slow == 40 else "ok")
    if slow < 40:
        assert finding["cause"] is None and "within the limit" in finding["text"]
        assert f"{slow} of {1500 + slow:,} readings" in finding["reason"]


def test_two_missing_days_of_seven(conn):
    site = make_site(conn)
    start = NOW - 7 * DAY
    gap = start + 2 * DAY, start + 4 * DAY
    for a, b, first in ((start, gap[0], 0), (gap[1], NOW, 500)):
        covered(conn, site, a, b)
        fill(conn, site, a, b, 200, 200, 60, first)
    covered(conn, site, *gap, status="failed", error="Citrix Monitor did not answer in time")
    summary = trends.summarize(conn, site, start, NOW)
    source = summary["coverage"]["sources"]["latency"]
    assert source["percent"] == pytest.approx(71.4, abs=0.1)
    assert source["gaps"] == [{"start": gap[0], "end": gap[1]}]
    assert source["last_error"] == "Citrix Monitor did not answer in time"
    assert not summary["coverage"]["enough"]
    for area in ("network", "logons", "hosts"):
        assert summary["findings"][area]["status"] == "not_enough_data"
    assert "71.4%" in summary["findings"]["network"]["reason"]
    inside = [
        p
        for at, p in zip(summary["times"], summary["network"]["series"]["rtt_p95"], strict=True)
        if gap[0] <= at < gap[1]
    ]
    assert len(inside) == 48
    assert set(inside) == {None}
    assert summary["network"]["series"]["rtt_p95"][0] is not None


def test_one_late_collection_does_not_cover_hosts_or_old_latency(conn):
    site = make_site(conn)
    conn.execute(
        "INSERT INTO collections (site_id, source, window_start, window_end, status) "
        "SELECT %s, s, %s, %s, 'ok' FROM unnest(ARRAY['latency','logons','hosts']) s",
        (site.id, NOW - 4 * DAY, NOW),
    )
    sources = trends.summarize(conn, site, NOW - 4 * DAY, NOW)["coverage"]["sources"]
    assert sources["logons"]["percent"] == 100
    assert sources["latency"]["percent"] == 25
    assert sources["hosts"]["percent"] < 1
    assert sources["probes"]["percent"] == 0


def test_sources_that_are_not_set_up_do_not_lower_coverage(conn):
    site = make_site(conn, sampled_hosts=[], tcp_targets=[])
    covered(conn, site, NOW - DAY, NOW, ("latency", "logons", "failures"))
    summary = trends.summarize(conn, site, NOW - DAY, NOW)
    assert summary["coverage"]["percent"] == 100
    assert summary["findings"]["hosts"]["status"] == "not_set_up"


# Logons --------------------------------------------------------------------


@pytest.mark.parametrize("days", [1, 7])
def test_slow_logons_name_the_slowest_phase_and_skip_unread_ones(conn, days):
    site = make_site(conn)
    start = NOW - days * DAY
    covered(conn, site, start, NOW)
    phases = {"brokering": 500, "gpo": 25_000, "profile_load": 4000, "hdx": None}
    rows = [logon(at, 40_000, i, phases) for i, at in enumerate(spread(start, NOW, 60))]
    trends.store(conn, site, "logon", rows, KEY)
    summary = trends.summarize(conn, site, start, NOW)
    assert summary["slowest_phase"]["phase"] == "gpo"
    unread = next(p for p in summary["logons"]["phases"] if p["phase"] == "hdx")
    assert (unread["count"], unread["p95"]) == (0, None)
    finding = summary["findings"]["logons"]
    assert (finding["status"], finding["cause"], finding["samples"]) == ("problem", "gpo", 60)
    assert "group policy takes the longest" in finding["text"]
    assert summary["logons"]["slow"] == 60
    assert summary["verdict"]["area"] == "logons"
    assert summary["by_user"][0]["count"] == 60
    assert len(summary["by_user"][0]["user"]) == 12


def test_quick_logons_are_ok_and_exactly_the_limit_is_not_slow(conn):
    site = make_site(conn)
    covered(conn, site, NOW - DAY, NOW)
    rows = [logon(at, 30_000, i) for i, at in enumerate(spread(NOW - DAY, NOW, 40))]
    trends.store(conn, site, "logon", rows, KEY)
    summary = trends.summarize(conn, site, NOW - DAY, NOW)
    assert summary["findings"]["logons"]["status"] == "ok"
    assert summary["logons"]["slow"] == 0
    assert summary["slowest_phase"] is None


def test_shift_windows_follow_the_clock_across_daylight_saving(conn):
    """New York moved to summer time on 8 March 2026: 07:00 is 12:00 UTC before it and 11:00 UTC after."""
    site = make_site(conn, timezone="America/New_York", shift_windows=["06:30-07:30", "23:30-00:30"])
    rows = [
        logon(datetime(2026, 3, 7, 12, 0, tzinfo=UTC), 10_000, 1),
        logon(datetime(2026, 3, 7, 11, 0, tzinfo=UTC), 99_000, 2),  # 06:00, outside
        logon(datetime(2026, 3, 9, 11, 0, tzinfo=UTC), 10_000, 3),
        logon(datetime(2026, 3, 9, 12, 0, tzinfo=UTC), 99_000, 4),  # 08:00, outside
        logon(datetime(2026, 3, 9, 4, 10, tzinfo=UTC), 20_000, 5),  # 00:10, across midnight
    ]
    trends.store(conn, site, "logon", rows, KEY)
    start, end = datetime(2026, 3, 6, tzinfo=UTC), datetime(2026, 3, 11, tzinfo=UTC)
    morning, night = trends.summarize(conn, site, start, end)["shift_windows"]
    assert (morning["window"], morning["count"]) == ("06:30-07:30", 2)
    assert morning["p95"] == pytest.approx(10_000, rel=0.03)
    assert night["count"] == 1


# Hosts, probes, failures ---------------------------------------------------


@pytest.mark.parametrize(("read_ms", "status"), [(40.0, "problem"), (3.0, "ok"), (15.0, "ok")])
def test_host_finding(conn, read_ms, status):
    site = make_site(conn)
    covered(conn, site, NOW - DAY, NOW)
    rows = []
    for at in spread(NOW - DAY, NOW, 40):
        rows.append({"host": "srv1", "at": at, "metrics": {"disk_read_ms": read_ms, "cpu_percent": 50.0}})
        rows.append({"host": "srv2", "at": at, "metrics": {"disk_read_ms": 2.0, "disk_write_ms": None}})
    trends.store(conn, site, "host_sample", rows, KEY)
    summary = trends.summarize(conn, site, NOW - DAY, NOW)
    finding = summary["findings"]["hosts"]
    assert finding["status"] == status
    assert "srv1" in finding["reason"]
    assert summary["hosts"]["by_host"][0]["host"] == "srv1"
    assert "disk_write_ms" not in summary["hosts"]["metrics"]
    assert summary["hosts"]["metrics"]["cpu_percent"]["p50"] == 50


@pytest.mark.parametrize("days", [1, 7])
def test_probes_and_failures(conn, days):
    site = make_site(conn)
    start = NOW - days * DAY
    common = {"source": "App server", "target": "gw:443", "attempts": 10}
    rows = [
        common | {"at": start + HOUR, "failures": 0, "p50_ms": 5.0, "p95_ms": 9.0},
        common | {"at": start + 2 * HOUR, "failures": 10, "p50_ms": None, "p95_ms": None},
    ]
    trends.store(conn, site, "probe", rows, KEY)
    failures = [
        {"failure_key": str(i), "at": start + HOUR, "reason": r} for i, r in enumerate(["A", "B", "B"])
    ]
    trends.store(conn, site, "failure", failures, KEY)
    summary = trends.summarize(conn, site, start, NOW)
    (probe,) = summary["probes"]
    assert (probe["source"], probe["target"]) == ("App server", "gw:443")
    assert (probe["attempts"], probe["failures"], probe["failure_percent"]) == (20, 10, 50)
    assert probe["p50"] == pytest.approx(5, rel=0.03)
    assert [f for f in probe["series"]["failures"] if f is not None] == [0, 10]
    assert summary["failures"]["count"] == 3
    assert summary["failures"]["by_reason"][0] == {"reason": "B", "count": 2}
    assert sum(summary["failures"]["series"]) == 3


# Lists, directions, comparison ---------------------------------------------


@pytest.mark.parametrize("days", [1, 7])
def test_worst_ten_ranks_names_with_enough_readings_first(conn, days):
    site = make_site(conn)
    start = NOW - days * DAY
    rows = []
    for m in range(14):
        for i, at in enumerate(spread(start, NOW, 12)):
            address = f"10.0.{m}.{i + 1}"
            rows.append(
                latency(at, 100 + 10 * m, 5, f"{m}-{i}", machine=f"vda{m:02}", client_address=address)
            )
    rows.append(latency(start, 9000, 5, "rare", machine="rare", client_address="10.9.9.9"))
    trends.store(conn, site, "session_latency", rows, KEY)
    summary = trends.summarize(conn, site, start, NOW)
    assert [r["name"] for r in summary["by_machine"]] == [f"vda{m:02}" for m in range(13, 3, -1)]
    assert summary["by_subnet"][0]["name"] == "10.0.13.0/24"
    assert summary["by_machine"][0]["slow_percent"] == 100
    assert summary["by_group"][0]["count"] == 169


@pytest.mark.parametrize(
    ("early", "late", "word"), [(60, 120, "rising"), (120, 60, "falling"), (60, 62, "steady")]
)
def test_direction(conn, early, late, word):
    site = make_site(conn)
    middle = NOW - 3.5 * DAY
    fill(conn, site, NOW - 7 * DAY, middle, 90, early, 5)
    fill(conn, site, middle, NOW, 90, late, 5, 90)
    assert trends.summarize(conn, site, NOW - 7 * DAY, NOW)["network"]["direction"] == word


@pytest.mark.parametrize("days", [1, 7])
def test_comparison_is_the_equal_period_before(conn, days):
    site = make_site(conn)
    start = NOW - days * DAY
    fill(conn, site, start - days * DAY, start, 50, 100, 5)
    fill(conn, site, start, NOW, 50, 150, 5, 50)
    assert trends.summarize(conn, site, start, NOW)["comparison"] is None
    summary = trends.summarize(conn, site, start, NOW, compare=True)
    before = summary["comparison"]
    assert (before["start"], before["end"]) == (start - days * DAY, start)
    assert before["change"]["rtt_p95"] == pytest.approx(50, abs=6)
    assert before["change"]["logon_p95"] is None
    assert len(before["network"]["series"]["rtt_p95"]) == len(summary["times"])


def test_machine_averages_stay_out_of_the_percentiles(conn):
    site = make_site(conn)
    rows = [
        latency(NOW - 3 * DAY, 900, None, session_key="machine:vda1", source="machine_average", user=None)
    ]
    trends.store(conn, site, "session_latency", rows, KEY)
    fill(conn, site, NOW - DAY, NOW, 5, 60, 5)
    summary = trends.summarize(conn, site, NOW - 7 * DAY, NOW)
    assert summary["network"]["count"] == 5
    assert summary["network"]["slow"] == 0
    assert summary["network"]["machine_average"]["count"] == 1
    assert any("Machine averages" in n for n in summary["notes"])


def test_hourly_percentiles_are_merged_not_averaged(conn):
    """One busy hour of quick sessions and one quiet hour of slow ones: the P50 is the busy hour's."""
    site = make_site(conn)
    a, b = NOW - 5 * DAY, NOW - 4 * DAY
    rows = [latency(a + timedelta(seconds=i), 50, 5, i) for i in range(99)] + [latency(b, 5000, 5, 999)]
    trends.store(conn, site, "session_latency", rows, KEY)
    network = trends.summarize(conn, site, NOW - 7 * DAY, NOW)["network"]
    assert network["p50"] == pytest.approx(50, rel=0.026)
    assert network["p95"] == pytest.approx(50, rel=0.026)


def test_scatter_and_empty_site(conn):
    site = make_site(conn)
    empty = trends.summarize(conn, site, NOW - 7 * DAY, NOW, compare=True)
    assert empty["network"]["p95"] is None
    assert empty["by_machine"] == [] and empty["probes"] == []
    fill(conn, site, NOW - DAY, NOW, 5, 200, 60)
    points = trends.summarize(conn, site, NOW - 7 * DAY, NOW)["network"]["scatter"]
    assert points[0] == {"rtt": 200, "network": 120, "cause": "network"}


def test_sites_do_not_mix_and_bad_periods_are_refused(conn):
    one, two = make_site(conn), make_site(conn, timezone="Europe/London")
    fill(conn, one, NOW - DAY, NOW, 5, 200, 60)
    assert trends.summarize(conn, two, NOW - 7 * DAY, NOW)["network"]["count"] == 0
    with pytest.raises(ValueError, match="before"):
        trends.summarize(conn, one, NOW, NOW - DAY)


def test_a_threshold_of_the_site_is_used(conn):
    site = make_site(conn, thresholds={"rtt_slow_ms": 300})
    fill(conn, site, NOW - DAY, NOW, 5, 200, 60)
    summary = trends.summarize(conn, site, NOW - DAY, NOW)
    assert summary["network"]["slow"] == 0
    assert summary["limits"]["rtt_slow_ms"] == 300


def test_ninety_days_of_data(conn):
    """A 30 day view within 2 seconds, and longer ranges from the summaries."""
    site = make_site(conn, timezone="Europe/London")
    conn.execute(
        """
        INSERT INTO session_latency (site_id, session_key, at, rtt_ms, latency_ms, user_hash, machine,
          delivery_group, client_subnet)
        SELECT %s, 's' || s, %s::timestamptz - n * interval '30 minutes', 40 + (s * n) %% 200, 5 + s %% 50,
          'u' || s, 'vda' || s %% 60, 'group' || s %% 5, '10.0.' || s %% 40 || '.0/24'
        FROM generate_series(1, 90 * 48) n, generate_series(1, 20) s""",
        (site.id, NOW),
    )
    trends.rollup(conn, NOW)
    conn.commit()
    conn.execute("ANALYZE")
    begin = time.perf_counter()
    summary = trends.summarize(conn, site, NOW - 30 * DAY, NOW)
    assert time.perf_counter() - begin < 2
    assert (summary["detail"], len(summary["times"])) == ("hourly", 720)
    assert summary["network"]["count"] == 30 * 48 * 20
    exact = conn.execute(
        "SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY rtt_ms) AS p FROM session_latency "
        "WHERE at >= %s AND at < %s",
        (NOW - 30 * DAY, NOW),
    ).fetchone()["p"]
    assert summary["network"]["p95"] == pytest.approx(exact, rel=0.03)
    assert len(summary["network"]["scatter"]) > 400
    quarter = trends.summarize(conn, site, NOW - 90 * DAY, NOW)
    assert quarter["detail"] == "hourly"
    assert "detailed data" in quarter["network"]["scatter_note"]
    year = trends.summarize(conn, site, NOW - 365 * DAY, NOW)
    assert year["detail"] == "daily"
    assert 365 <= len(year["times"]) <= 366
    assert year["network"]["count"] == 90 * 48 * 20
    points = year["network"]["series"]
    assert points["rtt_p95"][0] is None
    assert points["rtt_p95"][-2] == pytest.approx(exact, rel=0.06)
    assert sum(points["count"]) == year["network"]["count"]
    assert math.isclose(year["network"]["p50"], summary["network"]["p50"], rel_tol=0.06)
