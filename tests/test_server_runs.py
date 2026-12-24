"""Sign-in protection and the run engine."""

import json
import threading
import time

import pytest
import requests
from test_server_kit import ACCOUNT, PASSWORD, gone, kit, make_catalog, refused  # noqa: F401

import app.connect
from app import catalog
from app.models import RemoteError, SignInRefused, Site
from app.runs import RunEngine, StopSignal, is_excluded
from app.signin import GuardedPowerShell, normalise

# ruff: noqa: F811


def timeout(cause):
    err = RemoteError("timeout", "The server did not answer in time")
    err.__cause__ = cause
    return err


# Sign-in ------------------------------------------------------------------------
def test_wrong_password_reaches_one_server_only(kit):
    site = kit.site(license_server="lic1")
    kit.remote.answers = dict.fromkeys(("ddc1", "ddc2", "lic1"), refused())
    run = kit.run(site, ("one", "two"))
    assert run["status"] == "failed" and "refused" in run["message"]
    assert kit.remote.calls == [("ddc1", "whoami")]
    assert len(kit.sql("SELECT * FROM logon_refusals")) == 1
    assert len(kit.events("logon.failed")) == 1
    assert run["results"] == []


def test_unreachable_server_is_skipped_for_the_next(kit):
    site = kit.site()
    kit.remote.answers = {"ddc1": gone()}
    assert kit.run(site)["status"] == "done"
    assert kit.remote.calls == [("ddc1", "whoami"), ("ddc2", "whoami")]


def test_connect_timeout_allows_the_next_server_but_read_timeout_does_not(kit):
    site = kit.site()
    kit.remote.answers = {"ddc1": timeout(requests.exceptions.ConnectTimeout())}
    assert kit.run(site)["status"] == "done"
    kit.remote.calls.clear()
    kit.remote.answers = {"ddc1": timeout(requests.exceptions.ReadTimeout())}
    run = kit.run(site)
    assert run["status"] == "failed" and "ddc1" in run["message"]
    assert kit.remote.calls == [("ddc1", "whoami")]
    assert kit.sql("SELECT * FROM logon_refusals") == []


def test_all_servers_gone_is_not_a_refusal(kit):
    site = kit.site()
    kit.remote.answers = {"ddc1": gone(), "ddc2": gone()}
    run = kit.run(site)
    assert run["status"] == "failed" and "could be reached" in run["message"]
    assert kit.sql("SELECT * FROM logon_refusals") == []


def test_denied_remote_management_still_proves_the_password(kit):
    site = kit.site()
    kit.remote.answers = {"ddc1": RemoteError("denied", "no remote management")}
    assert kit.run(site)["status"] == "done"


def test_two_refusals_block_every_spelling_of_the_account_across_sites(kit):
    site, other = kit.site(), kit.site(name="Other")
    kit.remote.answers = {"ddc1": refused()}
    kit.run(site)
    kit.run(other, windows={"username": "SVC@corp.example", "password": "x"})
    kit.remote.calls.clear()
    kit.remote.answers = {}
    body = {"site_id": site, "packs": ["one"], "windows": {"username": "corp\\Svc", "password": "right"}}
    answer = kit.client.post("/api/runs", json=body)
    assert answer.status_code == 429 and "not tried again until" in answer.json()["message"]
    assert kit.remote.calls == [] and len(kit.events("account.refused")) == 1
    kit.sql("UPDATE logon_refusals SET at = at - interval '61 minutes'")
    assert kit.run(site)["status"] == "done"


def test_limit_comes_from_settings(kit):
    site = kit.site()
    kit.client.put("/api/settings", json={"logon_limit": {"tries": 1, "minutes": 5}})
    kit.remote.answers = {"ddc1": refused()}
    kit.run(site)
    body = {"site_id": site, "packs": ["one"], "windows": ACCOUNT}
    assert kit.client.post("/api/runs", json=body).status_code == 429


def test_parallel_runs_with_wrong_passwords_stop_at_the_limit(kit):
    """Different ones: the same password is not even sent a second time (see test_server_try_out.py)."""
    ids = [kit.site(name=f"s{i}") for i in range(5)]

    def slow(_script):
        time.sleep(0.05)
        raise refused()

    kit.remote.answers = {"ddc1": slow}
    answers = []
    for i in ids:
        wrong = ACCOUNT | {"password": f"made-up-{i}"}
        body = {"site_id": i, "packs": ["one"], "windows": wrong}
        answers.append(kit.client.post("/api/runs", json=body))
    for a in answers:
        if a.status_code == 201:
            kit.wait(a.json()["id"])
    assert len(kit.remote.calls) == 2


def test_refused_saved_account_is_marked_and_its_schedule_paused(kit):
    site, twin = kit.site(), kit.site(name="Twin")
    for one in (site, twin):
        body = {"username": "CORP\\svc", "secret": PASSWORD}
        kit.client.put(f"/api/sites/{one}/accounts/windows", json=body)
        kit.client.post("/api/schedules", json={"site_id": one, "kind": "collection"})
    kit.remote.answers = {"ddc1": refused()}
    kit.run(site, windows={"saved": True})
    for one in (site, twin):
        assert kit.client.get(f"/api/sites/{one}/accounts").json()[0]["state"] == "refused"
    assert all(s["paused_reason"] for s in kit.client.get("/api/schedules").json())
    kit.remote.calls.clear()
    again = {"site_id": twin, "packs": ["one"], "windows": {"saved": True}}
    assert kit.client.post("/api/runs", json=again).status_code == 409 and kit.remote.calls == []
    body = {"username": "CORP\\svc", "secret": "new"}
    assert kit.client.put(f"/api/sites/{site}/accounts/windows", json=body).json()[0]["state"] == "ready"
    paused = {s["site_id"]: s["paused_reason"] for s in kit.client.get("/api/schedules").json()}
    assert paused[site] is None and paused[twin]


def test_account_names_count_as_one():
    assert {normalise(n) for n in ("CORP\\JDoe", "jdoe@corp.example", " jdoe ")} == {"jdoe"}


class Inner:
    def __init__(self, bad):
        self.bad, self.calls = bad, []

    def run(self, host, script, params=None, timeout=60):
        self.calls.append(host)
        if host in self.bad:
            raise refused()
        return [{"h": host}]


def test_one_odd_server_does_not_stop_the_run_but_a_changed_password_does():
    inner, told = Inner({"odd"}), []
    guard = GuardedPowerShell(inner, told.append)
    guard.prove("good", lambda: inner.run("good", "whoami") and None)
    with pytest.raises(RemoteError):
        guard.run("odd", "x")
    assert guard.run("other", "x") == [{"h": "other"}] and told == []
    inner.bad = {"odd", "good", "other"}
    with pytest.raises(SignInRefused):
        guard.run("odd", "x")
    inner.calls.clear()
    with pytest.raises(SignInRefused):
        guard.run("third", "x")
    assert inner.calls == [] and len(told) == 1


def test_unproven_guard_sends_one_wrong_password_from_many_threads():
    inner, told = Inner({f"h{i}" for i in range(20)}), []
    guard = GuardedPowerShell(inner, told.append)

    def go(i):
        with pytest.raises(SignInRefused):
            guard.run(f"h{i}", "x")

    threads = [threading.Thread(target=go, args=(i,)) for i in range(20)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(inner.calls) == 1 and len(told) == 1


def test_shares_prove_the_account_when_no_server_is_given(kit, monkeypatch):
    from test_server_kit import replace_module

    seen = []

    class SmbShare:
        def __init__(self, credential):
            self.credential = credential

        def check(self, path):
            seen.append((path, self.credential.password.reveal()))

    replace_module(monkeypatch, app.connect, "smb", SmbShare=SmbShare)
    share = {"path": "\\\\files\\profiles", "engine": "auto"}
    site = kit.site(controllers=[], profile_shares=[share])
    assert kit.run(site)["status"] == "done"
    assert seen == [("\\\\files\\profiles", PASSWORD)] and kit.remote.calls == []


# Cloud ----------------------------------------------------------------------------
@pytest.fixture
def cloud(kit, monkeypatch):
    from test_server_kit import replace_module

    state = {"error": None, "calls": 0}

    class CloudClient:
        def __init__(self, site, credential, **_):
            pass

        def sign_in(self):
            state["calls"] += 1
            if state["error"]:
                raise state["error"]

    replace_module(monkeypatch, app.connect, "cloud", CloudClient=CloudClient)
    return state


def test_cloud_run_without_windows_marks_server_checks_not_applicable(kit, cloud):
    import dataclasses

    packs = kit.catalog.packs
    packs["two"] = dataclasses.replace(packs["two"], collect_cloud=lambda ctx: ctx.observe("T-03", "c", 1))
    site = kit.site("cloud", cloud_customer_id="abc")
    client = {"client_id": "id-1", "client_secret": PASSWORD}
    run = kit.run(site, ("one", "two"), windows=None, cloud=client)
    assert {r["check_id"]: r["status"] for r in run["results"]} == {
        "T-01": "not_applicable",
        "T-02": "not_applicable",
        "T-03": "ok",
    }
    assert run["account"] == "id-1" and kit.remote.calls == []
    none = kit.client.post("/api/runs", json={"site_id": site, "packs": ["two"]})
    assert none.status_code == 400
    cloud["error"] = refused()
    assert kit.run(site, ("two",), windows=None, cloud=client)["status"] == "failed"
    kit.run(site, ("two",), windows=None, cloud=client)
    body = {"site_id": site, "packs": ["two"], "cloud": client}
    assert kit.client.post("/api/runs", json=body).status_code == 429 and cloud["calls"] == 3


# Runs -------------------------------------------------------------------------------
def test_run_saves_results_with_titles_counts_and_thresholds(kit):
    site = kit.site(thresholds={"t_warn": 3})
    run = kit.run(site)
    assert run["status"] == "done" and run["finished_at"]
    assert [(r["check_id"], r["status"], r["title"]) for r in run["results"]] == [
        ("T-01", "warning", "First"),
        ("T-02", "warning", "Second"),
    ]
    assert run["thresholds"] == {"t_warn": 3} and run["account"] == "CORP\\svc"
    listed = kit.client.get(f"/api/runs?site_id={site}").json()
    assert listed[0]["counts"] == {"warning": 2}
    everything = json.dumps([run, listed, kit.sql("SELECT * FROM audit")], default=str)
    assert PASSWORD not in everything
    assert [len(kit.events(e)) for e in ("run.started", "run.finished")] == [1, 1]


def test_one_run_per_site_at_a_time_and_cancel(kit):
    site, other = kit.site(), kit.site(name="Other")
    started = threading.Event()

    def wait(ctx):
        ctx.observe("T-01", "srv1", 1)
        started.set()
        for _ in range(500):
            ctx.check_cancelled()
            time.sleep(0.01)

    kit.catalog.collect["one"] = wait
    body = {"site_id": site, "packs": ["one"], "windows": ACCOUNT}
    first = kit.client.post("/api/runs", json=body).json()["id"]
    assert started.wait(5)
    assert kit.client.post("/api/runs", json=body).status_code == 409
    assert kit.client.delete(f"/api/sites/{site}").status_code == 409
    assert kit.run(other, ("two",))["status"] == "done"
    assert kit.client.post(f"/api/runs/{first}/cancel").status_code == 202
    run = kit.wait(first)
    assert run["status"] == "cancelled" and [r["check_id"] for r in run["results"]] == ["T-01"]
    assert kit.client.post(f"/api/runs/{first}/cancel").status_code == 409
    kit.catalog.collect.clear()
    assert kit.run(site)["status"] == "done"


def test_faulty_pack_becomes_unknown_and_the_next_pack_still_runs(kit, caplog):
    def broken(ctx):
        ctx.observe("T-01", "srv1", 1)
        raise RuntimeError(PASSWORD)

    kit.catalog.collect["one"] = broken
    run = kit.run(kit.site(), ("one", "two"))
    assert {r["check_id"]: r["status"] for r in run["results"]} == {
        "T-01": "ok",
        "T-02": "unknown",
        "T-03": "ok",
    }
    assert run["status"] == "done_with_unknowns"
    assert PASSWORD not in json.dumps(run) and PASSWORD not in caplog.text


def test_silent_check_and_failed_read_are_unknown_never_left_out(kit):
    kit.catalog.collect["one"] = lambda ctx: ctx.failed("T-01", "srv1", "No answer")
    run = kit.run(kit.site())
    assert [(r["check_id"], r["status"]) for r in run["results"]] == [
        ("T-01", "unknown"),
        ("T-02", "unknown"),
    ]


def test_reported_twice_is_not_trusted(kit):
    def twice(ctx):
        for value in (1, 99):
            ctx.observe("T-01", "srv1", value)
        ctx.observe("T-02", "srv1", 1)
        ctx.observe("T-99", "srv1", 1)

    kit.catalog.collect["one"] = twice
    run = kit.run(kit.site())
    assert [(r["check_id"], r["status"]) for r in run["results"]] == [("T-01", "unknown"), ("T-02", "ok")]
    assert "more than once" in run["results"][0]["text"]


def test_exclusions_hide_results_and_are_counted(kit):
    def many(ctx):
        for name in ("Test-1", "corp\\test-2.corp.example", "prod-1"):
            ctx.observe("T-01", name, 99)
        ctx.observe("T-02", "TEST-1|D:", 99)

    kit.catalog.collect["one"] = many
    run = kit.run(kit.site(exclusions=["test-?"]))
    assert [r["entity"] for r in run["results"]] == ["prod-1"]
    assert run["excluded_count"] == 3 and run["exclusions"] == ["test-?"]


@pytest.mark.parametrize(
    ("entity", "pattern", "hidden"),
    [
        ("srv1", "srv", False),
        ("srv1", "SRV*", True),
        ("srv1", "s?v1", True),
        ("srv1.corp", "srv1", True),
        ("a.c", "a?c", True),
        ("a+c", "a+c", True),
        ("srv1", "", False),
        ("site|store|disk", "store", True),
    ],
)
def test_exclusion_patterns(entity, pattern, hidden):
    assert is_excluded(entity, [pattern]) is hidden


def test_many_results_and_records_from_many_threads(kit):
    def many(ctx):
        def one(i):
            ctx.observe("T-01", f"srv{i}", i % 20)
            ctx.record("host_sample", {"host": f"srv{i}"})
            ctx.record(
                "profile",
                {"root_path": "\\\\a\\b", "folder": f"u{i}", "engine": "CPM", "flags": ["big"]},
            )

        ctx.map(one, range(1000))
        ctx.observe("T-02", "srv1", 1)

    kit.catalog.collect["one"] = many
    site = kit.site()
    run = kit.run(site)
    assert run["status"] == "done" and len(run["results"]) == 1001
    assert len(kit.trends) == 1000
    assert kit.sql("SELECT count(*) AS n FROM profiles WHERE site_id = %s", site)[0]["n"] == 1000


def test_records_that_cannot_be_saved_are_said(kit):
    def bad(ctx):
        ctx.observe("T-01", "a", 1)
        ctx.observe("T-02", "a", 1)
        ctx.record("profile", {"root_path": "x", "nonsense": 1})

    kit.catalog.collect["one"] = bad
    run = kit.run(kit.site())
    assert run["status"] == "done_with_unknowns" and "profile" in run["message"]


def test_slow_pack_is_stopped_and_the_rest_continues(kit, monkeypatch):
    monkeypatch.setattr("app.runs.PACK_SECONDS", 0.1)

    def slow(ctx):
        for _ in range(300):
            ctx.check_cancelled()
            time.sleep(0.01)

    kit.catalog.collect["one"] = slow
    run = kit.run(kit.site(), ("one", "two"))
    by_check = {r["check_id"]: r for r in run["results"]}
    assert "too long" in by_check["T-01"]["text"] and by_check["T-03"]["status"] == "ok"


def test_stop_signal_restarts_its_clock_for_profile_scans():
    signal = StopSignal()
    signal.start_clock(0.05, from_last_result=True)
    time.sleep(0.03)
    signal.touch()
    time.sleep(0.03)
    assert not signal.is_set()
    time.sleep(0.05)
    assert signal.is_set() and not signal.cancelled


def test_runs_left_running_become_interrupted_at_start(kit):
    site = kit.site()
    kit.sql(
        "INSERT INTO runs (id, site_id, site_name, site_kind, packs, trigger, status)"
        " VALUES (gen_random_uuid(), %s, 'Main', 'onprem', '{one}', 'manual', 'running')",
        site,
    )
    engine = RunEngine(kit.state.db, kit.settings, kit.state.vault)
    assert engine.recover() == 1 and engine.recover() == 0
    run = kit.client.get("/api/runs").json()[0]
    assert run["status"] == "interrupted" and run["finished_at"]


def test_stopping_the_app_interrupts_a_run(kit):
    started = threading.Event()

    def wait(ctx):
        started.set()
        for _ in range(500):
            ctx.check_cancelled()
            time.sleep(0.01)

    kit.catalog.collect["one"] = wait
    body = {"site_id": kit.site(), "packs": ["one"], "windows": ACCOUNT}
    run_id = kit.client.post("/api/runs", json=body).json()["id"]
    assert started.wait(5)
    kit.state.engine.close(5)
    assert kit.sql("SELECT status FROM runs WHERE id = %s", run_id)[0]["status"] == "interrupted"


def test_sample_data_run_needs_no_account(kit):
    run = kit.run(kit.site("demo"), ("one", "two"), windows=None)
    assert run["status"] == "done" and len(run["results"]) == 3
    assert run["site_kind"] == "demo" and run["account"] is None
    assert kit.remote.calls == [] and kit.trends


def test_run_needs_an_account_known_packs_and_targets(kit):
    site, empty = kit.site(), kit.site(name="Empty", controllers=[])
    for body in (
        {"site_id": site, "packs": ["one"]},
        {"site_id": site, "packs": ["nope"], "windows": ACCOUNT},
        {"site_id": empty, "packs": ["one"], "windows": ACCOUNT},
    ):
        assert kit.client.post("/api/runs", json=body).status_code == 400
    body = {"site_id": site, "packs": ["one"], "windows": {"saved": True}}
    assert kit.client.post("/api/runs", json=body).status_code == 409
    assert kit.run(site)["status"] == "done"


def test_events_end_with_finished_live_and_later(kit):
    release = threading.Event()

    def held(ctx):
        ctx.progress("Reading srv1")
        ctx.observe("T-01", "srv1", 1)
        ctx.observe("T-02", "srv1", 1)
        release.wait(5)

    kit.catalog.collect["one"] = held
    body = {"site_id": kit.site(), "packs": ["one"], "windows": ACCOUNT}
    run_id = kit.client.post("/api/runs", json=body).json()["id"]
    threading.Timer(0.5, release.set).start()
    text = kit.client.get(f"/api/runs/{run_id}/events").text
    assert "event: progress" in text and text.count("event: result") == 2
    assert text.rstrip().split("\n\n")[-1].split("\n")[1] == "event: finished"
    kit.wait(run_id)
    later = kit.client.get(f"/api/runs/{run_id}/events").text
    assert later.count("event:") == 1 and "finished" in later


def test_kit_catalogue_matches_the_real_shape(monkeypatch):
    cat = make_catalog()
    monkeypatch.setattr(catalog, "_load", lambda: (cat.checks, cat.packs))
    assert [p.id for p in catalog.packs_for(Site(1, "x", "onprem", {}, {}))] == ["one", "two"]
