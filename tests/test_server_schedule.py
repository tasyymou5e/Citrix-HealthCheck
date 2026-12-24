"""When scheduled work starts, what stops it, and daily clean-up."""

import threading
import time
from datetime import UTC, datetime, timedelta
from datetime import time as clock
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from test_server_kit import PASSWORD, gone, kit, refused, replace_module  # noqa: F401

import app
import app.packs
from app.schedule import SOURCES, last_occurrence

# ruff: noqa: F811

NEW_YORK = ZoneInfo("America/New_York")
EVERY_DAY = list(range(7))


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def occurrences(at_time, start, hours):
    """Every different start the scheduler would see, looking once a minute."""
    row, found = {"days": EVERY_DAY, "at_time": at_time}, []
    for minute in range(hours * 60):
        planned = last_occurrence(row, NEW_YORK, start + timedelta(minutes=minute))
        if planned and planned not in found:
            found.append(planned)
    return found


def test_time_skipped_in_spring_runs_once():
    found = occurrences(clock(2, 30), at("2026-03-08T00:00"), 40)  # clocks go 02:00 -> 03:00 at 07:00 UTC
    assert found == [at("2026-03-07T07:30"), at("2026-03-08T07:30"), at("2026-03-09T06:30")]


def test_time_that_comes_twice_in_autumn_runs_once():
    found = occurrences(clock(1, 30), at("2026-11-01T00:00"), 32)  # clocks go 02:00 -> 01:00 at 06:00 UTC
    assert found == [at("2026-10-31T05:30"), at("2026-11-01T05:30"), at("2026-11-02T06:30")]


def test_only_the_chosen_days_in_the_site_time_zone():
    monday = {"days": [0], "at_time": clock(22, 0)}
    tuesday_utc = at("2026-01-06T04:00")  # Monday 23:00 in New York
    assert last_occurrence(monday, NEW_YORK, tuesday_utc) == at("2026-01-06T03:00")
    assert last_occurrence({"days": [], "at_time": clock(1)}, NEW_YORK, tuesday_utc) is None


@pytest.fixture
def work(kit):
    kit.scheduler = kit.state.scheduler
    kit.scheduler._maintained = datetime.now(UTC).date()
    return kit


def save(kit, site):
    body = {"username": "CORP\\svc", "secret": PASSWORD}
    assert kit.client.put(f"/api/sites/{site}/accounts/windows", json=body).status_code == 200


def health(kit, site, when, **more):
    body = {"site_id": site, "kind": "health", "packs": ["one"], "days": EVERY_DAY, "at_time": when}
    answer = kit.client.post("/api/schedules", json=body | more)
    assert answer.status_code == 201, answer.text
    return answer.json()["id"]


def runs(kit):
    return kit.client.get("/api/runs").json()


def settle(kit):
    for _ in range(200):
        if not kit.state.engine._live and not kit.scheduler._collecting:
            time.sleep(0.1)
            return
        time.sleep(0.03)


DAY = at("2030-01-07T00:00")


def test_health_run_starts_once_at_its_time(work):
    site = work.site()
    save(work, site)
    health(work, site, "05:00")
    work.scheduler.tick(DAY + timedelta(hours=4, minutes=59))
    assert runs(work) == []
    for minute in (0, 1, 2):
        work.scheduler.tick(DAY + timedelta(hours=5, minutes=minute))
        settle(work)
    assert [(r["trigger"], r["status"]) for r in runs(work)] == [("schedule", "done")]
    assert work.client.get("/api/schedules").json()[0]["last_success"]


def test_new_schedule_whose_time_just_passed_waits_for_tomorrow(work):
    site = work.site()
    save(work, site)
    health(work, site, "05:00")
    work.scheduler.tick(DAY + timedelta(hours=5, minutes=30))
    settle(work)
    assert runs(work) == []


def test_health_run_waits_for_a_busy_site_and_missed_ones_are_not_started_late(work):
    site = work.site()
    save(work, site)
    health(work, site, "05:00")
    work.state.engine._busy.add(site)
    work.scheduler.tick(DAY + timedelta(hours=5))
    work.scheduler.tick(DAY + timedelta(hours=5, minutes=20))
    assert runs(work) == []
    work.state.engine._busy.discard(site)
    work.scheduler.tick(DAY + timedelta(hours=5, minutes=30))
    settle(work)
    assert len(runs(work)) == 1
    work.scheduler.tick(DAY + timedelta(days=1, hours=9))
    settle(work)
    assert len(runs(work)) == 1


def test_health_run_without_a_usable_account_pauses_with_a_reason(work):
    site = work.site()
    health(work, site, "05:00")
    work.scheduler.tick(DAY + timedelta(hours=5))
    found = work.client.get("/api/schedules").json()[0]
    assert "No Windows account" in found["paused_reason"] and runs(work) == []
    assert len(work.events("schedule.paused")) == 1
    save(work, site)
    assert work.client.get("/api/schedules").json()[0]["paused_reason"] is None


def notify_with(kit, monkeypatch, sent=True):
    calls = []

    def answer(name):
        def send(conn, settings, run_id, vault=None):
            calls.append(name)
            return SimpleNamespace(sent=sent, reason=None if sent else "The mail server refused")

        return send

    replace_module(monkeypatch, app, "notify", send_report=answer("report"), send_syslog=answer("syslog"))
    kit.client.put(
        "/api/settings",
        json={
            "mail": {"enabled": True, "host": "smtp", "from": "a@x.example", "to": ["b@x.example"]},
            "syslog": {"enabled": True, "host": "log1"},
        },
    )
    return calls


@pytest.mark.parametrize(
    ("policy", "value", "expected"),
    [
        ("always", 1, ["report", "syslog"]),
        ("problems", 1, ["syslog"]),
        ("problems", 99, ["report", "syslog"]),
        ("never", 99, ["syslog"]),
    ],
)
def test_reports_follow_the_policy(work, monkeypatch, policy, value, expected):
    calls = notify_with(work, monkeypatch)

    def collect(ctx):
        ctx.observe("T-01", "a", value)
        ctx.observe("T-02", "a", 1)

    work.catalog.collect["one"] = collect
    site = work.site()
    save(work, site)
    health(work, site, "05:00", send_report=policy)
    work.scheduler.tick(DAY + timedelta(hours=5))
    settle(work)
    assert calls == expected


def test_failed_send_is_recorded_as_failed(work, monkeypatch):
    notify_with(work, monkeypatch, sent=False)
    site = work.site()
    save(work, site)
    health(work, site, "05:00", send_report="always")
    work.scheduler.tick(DAY + timedelta(hours=5))
    settle(work)
    detail = work.events("report.sent")[0]["detail"]
    assert detail["sent"] is False and "refused" in detail["reason"]


# Trend collection ------------------------------------------------------------------
@pytest.fixture
def monitor(work, monkeypatch):
    state = SimpleNamespace(calls=[], outcome=dict.fromkeys(SOURCES), hold=None)

    def collect_once(ctx, since, until):
        state.calls.append((since, until))
        if state.hold:
            state.hold.wait(5)
        ctx.record("session_latency", {"session_key": "a"})
        ctx.record("logon", {"logon_key": "b"})
        return dict(state.outcome)

    replace_module(monkeypatch, app.packs, "monitor", collect_once=collect_once)
    return state


def collection(kit, **config):
    site = kit.site(**config)
    kit.client.post("/api/schedules", json={"site_id": site, "kind": "collection", "every_minutes": 5})
    return site


def test_collection_runs_every_five_minutes_and_saves_what_it_read(work, monitor):
    site = collection(work)
    save(work, site)
    for minute in range(0, 12):
        work.scheduler.tick(DAY + timedelta(minutes=minute))
        settle(work)
    assert [until for _, until in monitor.calls] == [DAY + timedelta(minutes=m) for m in (0, 5, 10)]
    found = work.client.get(f"/api/collections?site_id={site}").json()
    assert len(found) == 15 and {c["status"] for c in found} == {"ok"}
    assert {c["source"]: c["rows"] for c in found}["latency"] == 1
    assert {k for k, _ in work.trends} == {"session_latency", "logon"}
    assert work.events("account.used")[0]["account"] == "CORP\\svc"


def test_failed_source_is_read_again_from_where_it_stopped(work, monitor):
    site = collection(work)
    save(work, site)
    work.scheduler.tick(DAY)
    settle(work)
    assert monitor.calls[0][0]["latency"] == DAY - timedelta(hours=24, minutes=10)
    monitor.outcome["latency"] = "Monitor did not answer"
    for minute in (5, 10):
        work.scheduler.tick(DAY + timedelta(minutes=minute))
        settle(work)
    since = monitor.calls[2][0]
    assert since["latency"] == DAY - timedelta(minutes=10)
    assert since["logons"] == DAY - timedelta(minutes=5)
    failed = [c for c in work.client.get(f"/api/collections?site_id={site}").json() if c["error"]]
    assert {c["source"] for c in failed} == {"latency"}


def test_collections_of_one_site_never_overlap(work, monitor):
    site = collection(work)
    save(work, site)
    monitor.hold = threading.Event()
    work.scheduler.tick(DAY)
    for _ in range(100):
        if monitor.calls:
            break
        time.sleep(0.02)
    work.scheduler.tick(DAY + timedelta(minutes=5))
    time.sleep(0.2)
    assert len(monitor.calls) == 1
    monitor.hold.set()
    settle(work)
    work.scheduler.tick(DAY + timedelta(minutes=10))
    settle(work)
    assert len(monitor.calls) == 2


def test_collection_pauses_when_the_account_is_missing_changed_or_refused(work, monitor):
    site = collection(work)
    work.scheduler.tick(DAY)
    settle(work)
    paused = lambda: work.client.get("/api/schedules").json()[0]["paused_reason"]  # noqa: E731
    assert paused() == "Trending is off: save an account to turn it on"
    save(work, site)
    body = {"name": "Main", "kind": "onprem", "config": {"controllers": ["ddc7"]}}
    work.client.put(f"/api/sites/{site}", json=body)
    work.scheduler.tick(DAY + timedelta(minutes=10))
    settle(work)
    assert "again" in paused()
    save(work, site)
    work.remote.answers = {"ddc7": refused()}
    for minute in (20, 30, 40):
        work.scheduler.tick(DAY + timedelta(minutes=minute))
        settle(work)
    assert "refused" in paused() and len(work.remote.calls) == 1 and monitor.calls == []


def test_unreachable_site_is_a_failed_collection_not_a_pause(work, monitor):
    site = collection(work)
    save(work, site)
    work.remote.answers = {"ddc1": gone(), "ddc2": gone()}
    work.scheduler.tick(DAY)
    settle(work)
    found = work.client.get(f"/api/collections?site_id={site}").json()
    assert {c["status"] for c in found} == {"failed"} and len(found) == 5
    assert work.client.get("/api/schedules").json()[0]["paused_reason"] is None


def test_sample_data_collects_without_an_account(work):
    seen = []
    for name in ("network", "logons", "hosts"):
        work.catalog.packs[name]  # the demo fake walks these three
    site = collection(work, kind="demo")
    work.scheduler.tick(DAY)
    settle(work)
    seen = work.client.get(f"/api/collections?site_id={site}").json()
    assert {c["status"] for c in seen} == {"ok"} and work.trends


def test_second_collection_for_a_site_is_refused(work):
    site = collection(work)
    again = work.client.post("/api/schedules", json={"site_id": site, "kind": "collection"})
    assert again.status_code == 409


def test_schedule_rules_and_changes(work):
    site = work.site()
    bad = {"site_id": site, "kind": "health", "packs": ["one"], "days": [], "at_time": "05:00"}
    assert work.client.post("/api/schedules", json=bad).status_code == 400
    assert work.client.post("/api/schedules", json=bad | {"at_time": "25:00"}).status_code == 422
    made = health(work, site, "05:00")
    body = bad | {"days": [1, 1, 0], "at_time": "06:15", "enabled": False}
    found = work.client.put(f"/api/schedules/{made}", json=body).json()
    assert (found["days"], found["at_time"], found["enabled"]) == ([0, 1], "06:15", False)
    assert work.client.delete(f"/api/schedules/{made}").status_code == 204
    assert work.client.get("/api/schedules").json() == []


# Daily work ---------------------------------------------------------------------------
def test_daily_work_summarises_first_keeps_the_audit_trail_and_marks_it(work):
    site = work.site("demo")
    run = work.run(site, windows=None)
    work.sql("UPDATE runs SET started_at = now() - interval '20 months' WHERE id = %s", run["id"])
    recent = work.run(site, windows=None)
    work.sent.clear()
    before = len(work.sql("SELECT id FROM audit"))
    work.scheduler._maintained = None
    work.scheduler.tick(datetime.now(UTC))
    for _ in range(100):
        if work.events("data.cleaned"):
            break
        time.sleep(0.05)
    assert work.sent == ["rollup", "purge 30 13"]
    assert [r["id"] for r in runs(work)] == [recent["id"]]
    assert len(work.sql("SELECT id FROM audit")) == before + 1
    checked = work.client.get("/api/audit/verify").json()
    assert checked["ok"] is True and checked["anchors"] == 1


def test_audit_mark_is_written_even_when_the_summaries_fail(work, monkeypatch):
    def broken(_conn, _until):
        raise RuntimeError("no")

    monkeypatch.setattr(app.trends, "rollup", broken)
    with pytest.raises(RuntimeError):
        work.scheduler.maintain(datetime.now(UTC))
    assert work.client.get("/api/audit/verify").json()["anchors"] == 1
    assert "rollup" not in work.sent and not [s for s in work.sent if s.startswith("purge")]
