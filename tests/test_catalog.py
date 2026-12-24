"""The real catalog against the agreed check list, and the sample data against the real catalog."""

from __future__ import annotations

import importlib
import json
import re
import time
import uuid
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app import audit, catalog, db, demo, demo_site, demo_trends, settings, sites, trends
from app.context import Context
from app.models import Check, Observation, RemoteError, Site
from app.packs import output, profiles
from tests.conftest import ListSink

LIST = Path(__file__).parent.parent / "docs/check-list.md"
ROW = re.compile(r"^\| ([A-Z]+-\d\d) \| ([^|]+) \| ([^|]+) \|", re.M)
ONPREM, CLOUD = frozenset({"onprem"}), frozenset({"cloud"})
BOTH = ONPREM | CLOUD
WHERE = {"onprem": (ONPREM, False), "cloud": (CLOUD, False), "both": (BOTH, False), "pvs": (BOTH, True)}
# The 21 planned packs, and which groups of the list each one holds.
PLANNED = {
    "site": "SITE",
    "controllers": "DDC",
    "connectors": "CC",
    "storefront": "SF",
    "licensing": "LIC",
    "catalogs": "CAT",
    "groups": "DG TAG",
    "failures": "FAIL",
    "hypervisors": "HYP",
    "vda-single": "VDI",
    "vda-multi": "RDS",
    "stuck": "STK",
    "protocol": "ICA",
    "pvs-farm": "PVF",
    "pvs-servers": "PVS",
    "pvs-vdisks": "PVD",
    "pvs-targets": "PVT",
    "profiles": "PRO",
    "network": "NET",
    "logons": "LOG",
    "hosts": "HST",
}
NOW = datetime(2026, 12, 23, 15, 20, tzinfo=UTC)
DEMO = Site(7, "Sample hospital", "demo", {}, {})


def planned() -> dict[str, str]:
    """{check ID: where}. The groups from the guides have no Where column and apply everywhere."""
    rows = ROW.findall(LIST.read_text(encoding="utf-8"))
    assert len(rows) == len({r[0] for r in rows}), "the list itself repeats an ID"
    return {number: where.strip() if where.strip() in WHERE else "both" for number, _title, where in rows}


# The catalog ------------------------------------------------------------------
def _module(name: str):
    return importlib.import_module(name if "." in name else f"app.packs.{name}")


def test_every_planned_check_exists_once_and_nothing_else():
    ids = [check.id for module in map(_module, catalog.MODULES) for check in module.CHECKS]
    assert [i for i, n in Counter(ids).items() if n > 1] == []
    assert sorted(set(planned()) - set(ids)) == []
    assert sorted(set(ids) - set(planned())) == []
    assert len(ids) == 385


def test_kinds_and_pvs_flags_match_the_list():
    wrong = {}
    for number, where in planned().items():
        check = catalog.checks()[number]
        if (frozenset(check.kinds), check.needs_pvs) != (frozenset(WHERE[where][0]), WHERE[where][1]):
            wrong[number] = (where, sorted(check.kinds), check.needs_pvs)
    assert wrong == {}


def test_the_21_planned_packs_hold_their_groups():
    packs = catalog.all_packs()
    assert set(packs) == {*PLANNED, "output"}, "the app's own checks form one more pack"
    for name, groups in PLANNED.items():
        wanted = {i for i in planned() if i.split("-")[0] in groups.split()}
        if name == "pvs-farm":
            wanted.add("OUT-03")
        assert set(packs[name].checks) == wanted, name
        assert packs[name].needs_pvs == name.startswith("pvs-"), name
    assert set(packs["output"].checks) == {i for i in planned() if i.startswith("OUT-")} - {"OUT-03"}


def test_every_check_is_in_one_pack():
    used = Counter(check for pack in catalog.all_packs().values() for check in pack.checks)
    assert [i for i, n in used.items() if n > 1] == []
    assert set(used) == set(catalog.checks())


def test_a_threshold_name_has_one_default():
    defaults = defaultdict(set)
    for check in catalog.checks().values():
        for name, value in check.thresholds.items():
            defaults[name].add(json.dumps(value))
    assert {name: found for name, found in defaults.items() if len(found) > 1} == {}


def test_packs_and_checks_have_plain_words():
    for pack in catalog.all_packs().values():
        for text in (pack.title, pack.description):
            assert text == text.strip() and text[0].isupper() and "_" not in text, (pack.id, text)
        assert 3 <= len(pack.title) <= 40, pack.id
        assert len(pack.description.split()) >= 4 and pack.description.endswith("."), pack.id
    titles = Counter(pack.title.casefold() for pack in catalog.all_packs().values())
    assert max(titles.values()) == 1
    for check in catalog.checks().values():
        assert check.title.strip() and "_" not in check.title and check.value_doc, check.id


def _all_checks() -> list[Check]:
    return list(catalog.checks().values())


@pytest.mark.parametrize("check", _all_checks(), ids=lambda c: c.id)
def test_a_failed_reading_is_never_ok(check):
    failed = Observation(check.id, "x", "failed", reason="The server did not answer")
    verdict = catalog.evaluate(failed, {})
    assert (verdict.status, verdict.text) == ("unknown", "The server did not answer")
    # What a collector does with a reading that has no value, or with the error itself
    sink = ListSink()
    ctx = Context(DEMO, sink, None, None, None)
    ctx.observe(check.id, "nothing", None)
    ctx.failed(check.id, "error", RemoteError("timeout", "No answer"))
    assert {sink.status(check.id, entity) for entity in ("nothing", "error")} == {"unknown"}


# Sample data ------------------------------------------------------------------
@pytest.fixture
def frozen(monkeypatch):
    monkeypatch.setattr(demo_site, "now", lambda: NOW)


def read_all(site: Site = DEMO) -> ListSink:
    sink = ListSink()
    ctx = Context(site, sink, None, None, None)
    for pack in catalog.all_packs().values():
        before = len(sink.observations)
        demo.collect(ctx, pack)
        ids = {o.check for o in sink.observations[before:]}
        assert ids == set(pack.checks), pack.id
    return sink


def test_every_check_of_every_pack_has_a_believable_value(frozen):
    sink = read_all()
    statuses, odd = Counter(), []
    valued = set()
    for obs in sink.observations:
        verdict = catalog.evaluate(obs, {})
        statuses[verdict.status] += 1
        if obs.read == "ok":
            valued.add(obs.check)
            json.dumps(obs.value)
            if verdict.text.startswith("Unexpected value"):
                odd.append((obs.check, obs.entity, obs.value, verdict.text))
    assert odd == []
    assert set(statuses) == {"ok", "warning", "error", "unknown", "info", "not_applicable"}
    # Not applicable to this hospital: manual step, devices that only cache in RAM or on disk, no default vDisk
    missing = {"NET-10", "PVT-15", "PVT-18", "PVT-19"}
    # Read from the stored results of a run, which this test does not have. See test_demo_output.py
    assert set(catalog.checks()) - valued == missing | {"OUT-01", "OUT-02", "OUT-05", "OUT-07"}


def test_problems_are_modest_and_varied(frozen):
    sink = read_all()
    found = defaultdict(set)
    count = Counter()
    for obs in sink.observations:
        status = catalog.evaluate(obs, {}).status
        found[status].add(obs.check.split("-")[0])
        count[status] += 1
    judged = count["ok"] + count["warning"] + count["error"]
    assert count["ok"] / judged > 0.93
    assert 5 <= count["error"] <= 40 and len(found["error"]) >= 5, (count, found["error"])
    assert 10 <= count["warning"] <= 80 and len(found["warning"]) >= 8, (count, found["warning"])
    assert count["unknown"] >= 10


def test_one_entity_is_reported_once_per_check(frozen):
    seen = Counter((o.check, o.entity) for o in read_all().observations)
    assert [k for k, n in seen.items() if n > 1] == []


def test_same_site_gives_the_same_data_and_another_site_does_not(frozen):
    first, again = read_all(), read_all()
    assert first.observations == again.observations and first.records == again.records
    other = read_all(Site(8, "Second hospital", "demo", {}, {}))
    assert other.observations != first.observations


def test_nothing_was_seen_later_than_now(frozen, monkeypatch):
    """Just after midnight, when a time worked out from the start of the day is easily in the future."""
    early = NOW.replace(hour=0, minute=5)
    monkeypatch.setattr(demo_site, "now", lambda: early)
    later = {
        (seen.check, moment)
        for seen in read_all().observations
        for moment in re.findall(r"\d{4}-\d\d-\d\dT[\d:.]+(?:\+00:00|Z)", json.dumps(seen.value, default=str))
        if datetime.fromisoformat(moment) > early
    }
    expiry = {"LIC-14", "LIC-15", "LIC-18", "LIC-23", "LIC-24", "LIC-25"}
    assert {check for check, _ in later} <= expiry


def test_the_story_is_the_same_in_every_pack(frozen):
    sink = read_all()
    lost = f"{demo_site.LOST}.{demo_site.DNS}"
    registration = next(i for i in catalog.all_packs()["vda-single"].checks if _title(i) == "Registration")
    assert sink.status(registration, lost) == "error"
    assert sink.status("PVT-03", demo_site.LOST) != "ok"
    assert sink.status("DG-12", "Ward desktops") == "warning"
    assert any(o.check == "FAIL-01" and o.value == lost for o in sink.observations)
    assert sink.status("HST-01", f"{demo_site.SLOW_DISK}.{demo_site.DNS}") == "error"


def _title(check: str) -> str:
    return catalog.checks()[check].title.split(" ")[0]


def test_only_made_up_names_and_reserved_addresses(frozen):
    text = json.dumps([(o.entity, o.value) for o in read_all().observations])
    for address in re.findall(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])", text):
        known_versions = ("7.41.", "2402.", "10.0.", "7.29.")
        assert address.startswith(("192.0.2.", "198.51.100.", "203.0.113.", *known_versions)), address
    for name in re.findall(r"\b[\w-]+-(?:DDC|SF|PVS|VDI|RDS|LIC|SQL|FS|HV|CC)[\w-]*\b", text):
        assert name.startswith("SAMPLE-"), name


def test_profiles_include_large_stale_duplicate_and_unreadable(frozen):
    records = read_all().records["profile"]
    assert len({(r["root_path"], r["folder"]) for r in records}) == len(records)
    sizes = [r["size_bytes"] for r in records if r["size_bytes"] is not None]
    assert sum(s > 15 * 1024**3 for s in sizes) >= 2
    assert (
        sum(r["last_write"] is not None and NOW - r["last_write"] > timedelta(days=90) for r in records) >= 4
    )
    unreadable = [r for r in records if r["size_bytes"] is None]
    assert unreadable and all(profiles.INCOMPLETE in r["flags"] for r in unreadable)
    engines = defaultdict(set)
    for record in records:
        engines[record["username"]].add(record["engine"])
    assert sum({"FSLogix", "CPM"} <= kinds for kinds in engines.values()) >= 2


def test_trend_records_keep_their_key_and_values(frozen, monkeypatch):
    def latency(at: datetime) -> dict:
        monkeypatch.setattr(demo_site, "now", lambda: at)
        sink = ListSink()
        demo.collect(Context(DEMO, sink, None, None, None), catalog.all_packs()["network"])
        assert all(r["at"] < at for r in sink.records["session_latency"])
        return {(r["session_key"], r["at"]): r for r in sink.records["session_latency"]}

    first, later = latency(NOW), latency(NOW + timedelta(hours=11))
    both = first.keys() & later.keys()
    assert len(both) > 200 and all(first[k] == later[k] for k in both)


# The history of a new sample site -----------------------------------------------
@pytest.fixture
def conn(database_url):
    db.migrate(database_url, None, None)
    with db.Database(database_url).connection() as found:
        yield found


def add_site(conn, kind: str = "demo", name: str = "Sample hospital", **config) -> Site:
    row = conn.execute(
        "INSERT INTO sites (name, kind, config, thresholds) VALUES (%s, %s, %s, '{}') RETURNING id",
        (name, kind, Jsonb(config)),
    ).fetchone()
    return Site(row["id"], name, kind, config, {})


@pytest.fixture
def seeded(conn, monkeypatch):
    monkeypatch.setattr(demo_site, "now", lambda: NOW)
    site = add_site(conn)
    began = time.monotonic()
    demo.seed_trends(conn, site, b"k" * 32)
    return conn, site, time.monotonic() - began


def _one(conn, query: str, *params):
    return conn.execute(query, params).fetchone()


def test_history_fills_every_table_in_a_few_seconds(seeded):
    conn, site, seconds = seeded
    assert seconds < 20, "a slow computer may need longer than the few seconds of a normal one"
    for table in ("session_latency", "logons", "host_samples", "probes", "failures", "collections"):
        row = _one(conn, f"SELECT count(*) AS n, min(at) AS first, max(at) AS last FROM {_dated(table)}")
        assert row["n"] > 40, table
        assert row["last"] - row["first"] > timedelta(days=28), table
        assert row["last"] <= NOW, table
    names = conn.execute("SELECT * FROM session_latency LIMIT 50").fetchall()
    assert "sample.user" not in str(names), "user names are stored as hashes only"


def _dated(table: str) -> str:
    return "(SELECT window_end AS at FROM collections) c" if table == "collections" else table


def test_collections_cover_all_30_days_with_one_failure(seeded):
    conn, site, _ = seeded
    rows = conn.execute("SELECT * FROM collections ORDER BY source, window_start, window_end").fetchall()
    sources = defaultdict(list)
    for row in rows:
        sources[row["source"]].append(row)
    assert set(sources) == {"latency", "logons", "failures", "hosts", "probes"}
    failed = [r for r in rows if r["status"] == "failed"]
    assert [r["source"] for r in failed] == ["latency"] and failed[0]["error"]
    for some in sources.values():
        good = [r for r in some if r["status"] == "ok"]
        assert all(a["window_end"] >= b["window_start"] for a, b in zip(good, good[1:], strict=False))
    total = _one(conn, "SELECT count(*) AS n FROM session_latency")["n"]
    assert sum(r["rows"] for r in sources["latency"]) == total


def test_history_shows_the_morning_peak(seeded):
    conn, site, _ = seeded
    query = """SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY total_ms) AS ms, count(*) AS n FROM logons
               WHERE extract(isodow FROM at) < 6 AND extract(hour FROM at) = ANY(%s)"""
    morning, evening = _one(conn, query, [7]), _one(conn, query, [18, 19])
    assert morning["n"] > 2 * evening["n"] > 0
    assert morning["ms"] > 1.2 * evening["ms"]


def test_history_has_one_network_and_one_disk_incident(seeded):
    conn, site, _ = seeded
    days = {}
    query = """SELECT date_trunc('day', at) AS day, client_subnet, machine,
                 percentile_cont(0.5) WITHIN GROUP (ORDER BY rtt_ms) AS rtt,
                 percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) AS latency
               FROM session_latency WHERE extract(hour FROM at) = ANY(%s) GROUP BY 1, 2, 3 HAVING count(*) > 5"""
    days["network"] = conn.execute(query, ([10, 11],)).fetchall()
    days["disk"] = conn.execute(query, ([13, 14, 15],)).fetchall()
    clinic = "198.51.100.0/24"
    bad = {r["day"] for r in days["network"] if r["rtt"] > 150 and 2 * r["latency"] >= 80}
    assert len(bad) == 1
    assert {r["client_subnet"] for r in days["network"] if r["rtt"] > 150} == {clinic}
    slow = {(r["day"], r["machine"]) for r in days["disk"] if r["rtt"] > 150 and 2 * r["latency"] < 30}
    assert len(slow) == 1 and demo_site.SLOW_DISK in next(iter(slow))[1]
    disk = _one(
        conn,
        "SELECT max((metrics->>'disk_write_ms')::float) AS ms FROM host_samples WHERE host LIKE %s",
        f"{demo_site.SLOW_DISK}%",
    )
    others = _one(
        conn,
        "SELECT max((metrics->>'disk_write_ms')::float) AS ms FROM host_samples WHERE host NOT LIKE %s",
        f"{demo_site.SLOW_DISK}%",
    )
    assert disk["ms"] > 50 and others["ms"] < 15


def saved_site(conn, site: Site) -> Site:
    return sites.load(conn, site.id)


def test_history_is_ready_for_the_trends_page(seeded):
    conn, site, _ = seeded
    assert site.config["sampled_hosts"] and saved_site(conn, site).config == site.config
    assert _one(conn, "SELECT count(DISTINCT hour) AS n FROM trend_hourly")["n"] > 700
    found = trends.summarize(conn, site, NOW - timedelta(days=30), NOW, compare=False)
    assert found["coverage"]["enough"]
    assert all(s["set_up"] and s["percent"] > 97 for s in found["coverage"]["sources"].values())
    assert found["network"]["count"] > 10000


def test_a_later_collection_adds_only_what_is_new(seeded, monkeypatch):
    conn, site, _ = seeded
    before = _one(conn, "SELECT count(*) AS n FROM session_latency")["n"]
    monkeypatch.setattr(demo_site, "now", lambda: NOW + timedelta(minutes=30))
    sink = ListSink()
    demo.collect(Context(site, sink, None, None, None), catalog.all_packs()["network"])
    rows = sink.records["session_latency"]
    trends.store(conn, site, "session_latency", rows, b"k" * 32)
    after = _one(conn, "SELECT count(*) AS n FROM session_latency")["n"]
    new = [r for r in rows if r["at"] >= demo_trends.last_step(NOW)]
    assert new and after == before + len(new)


def test_incidents_fall_on_working_days():
    for offset in range(14):
        today = datetime(2026, 12, 14, 12, tzinfo=UTC) + timedelta(days=offset)
        history = demo_trends.History(demo_site.Hospital(DEMO, today))
        for start, _end in (history.network_down, history.disk_slow):
            assert start.weekday() < 5
            assert isinstance(start.date(), date)


# The app's own reports and messages ---------------------------------------------
@pytest.fixture
def own_run(conn, database_url, monkeypatch, fake_context):
    """A run of a real site that is under way, with some stored results."""
    monkeypatch.setattr(
        output, "connect", lambda: psycopg.connect(database_url, row_factory=psycopg.rows.dict_row)
    )
    site = add_site(conn, "onprem", "Main", exclusions=["TEST*"], pvs_servers=["pvs1"])
    run = uuid.uuid4()
    conn.execute(
        "INSERT INTO runs (id, site_id, site_name, site_kind, packs, trigger, status, started_at, thresholds)"
        " VALUES (%s, %s, 'Main', 'onprem', %s, 'manual', 'running', now() - interval '90 seconds', '{}')",
        (run, site.id, ["site", "controllers", "output"]),
    )

    def add(check: str, status: str, value=None, entity: str = "x") -> None:
        conn.execute(
            "INSERT INTO results (run_id, check_id, pack, entity, status, value, text)"
            " VALUES (%s, %s, 'site', %s, %s, %s, '')",
            (run, check, entity, status, Jsonb(value)),
        )

    def read(kind: str = "onprem", thresholds: dict | None = None, **config) -> ListSink:
        conn.commit()
        sink = ListSink()
        made = Site(site.id, "Main", kind, site.config | config, thresholds or {})
        output.collect(Context(made, sink, None, None, None))
        return sink

    return conn, site, add, read


def value(sink: ListSink, check: str):
    return next(o for o in sink.observations if o.check == check)


def test_output_reads_the_results_of_this_run(own_run):
    _conn, _site, add, read = own_run
    for number, status in enumerate(["ok"] * 6 + ["warning", "error", "unknown", "info"]):
        add("SITE-01", status, entity=str(number))
    add("SITE-04", "info", "CORP-SITE")
    add("DDC-01", "info", "7.41.100.42")
    sink = read(thresholds={"pvs_retries_warning_above": 250})
    assert value(sink, "OUT-05").value == {"listed": 3, "total": 12}
    assert value(sink, "OUT-01").value["errors"] == 1
    assert 60 < value(sink, "OUT-01").value["score"] < 95
    assert 85 < value(sink, "OUT-02").value["seconds"] < 200
    assert value(sink, "OUT-06").value == "Main for Site CORP-SITE v7.41"
    assert value(sink, "OUT-04").value == ["TEST*"]
    assert value(sink, "OUT-11").value == 250
    assert "database" in value(sink, "OUT-07").value["not_read"]
    assert value(sink, "OUT-10").value == {"sites": 1, "scheduled": 0}


def test_output_reads_the_mail_and_log_settings_and_the_last_sending(own_run):
    conn, site, _add, read = own_run
    sink = read()
    assert sink.status("OUT-08", "Main") == sink.status("OUT-09", "Main") == "info"
    stored = settings.stored(conn)
    mail = stored["mail"] | {
        "enabled": True,
        "host": "mail.corp",
        "from": "a@corp.test",
        "to": ["b@corp.test"],
    }
    log = stored["syslog"] | {"enabled": True, "host": "siem.corp"}
    save(conn, mail=mail, syslog=log)
    for event, sent, reason in (("report.sent", True, None), ("syslog.sent", False, "Connection refused")):
        detail = {"sent": sent, "reason": reason}
        audit.record(conn, event, client="scheduler", site_id=site.id, detail=detail)
    sink = read()
    assert sink.status("OUT-09", "Main") == "ok"
    assert sink.status("OUT-08", "Main") == "warning"
    save(conn, mail=mail | {"from": ""})
    assert read().status("OUT-09", "Main") == "error"
    save(conn, mail=mail | {"use_password": True, "tls": "none"})
    assert read().status("OUT-09", "Main") == "error"


def save(conn, **groups) -> None:
    for name, found in groups.items():
        conn.execute(
            "INSERT INTO app_settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (name, Jsonb(found)),
        )


def test_output_without_a_database_is_unknown_and_says_why(fake_context, monkeypatch):
    def broken():
        raise psycopg.OperationalError("password=hunter2 refused")

    monkeypatch.setattr(output, "connect", broken)
    ctx, sink = fake_context()
    output.collect(ctx)
    unread = {o.check: o for o in sink.observations if o.read == "failed"}
    assert set(unread) == set(output.READERS)
    assert all("hunter2" not in (o.reason or "") for o in unread.values())
    assert sink.status("OUT-01", "Test") == "unknown"


def test_health_score_does_not_reward_unread_values():
    healthy = output.health_score({"ok": 10})
    assert healthy["score"] == 100
    assert (
        output.health_score({"ok": 10, "error": 5})["score"]
        < output.health_score({"ok": 10, "warning": 5})["score"]
    )
    assert output.health_score({"unknown": 10})["score"] is None
    assert output.health_score({"ok": 5, "unknown": 5})["coverage"] < 100
