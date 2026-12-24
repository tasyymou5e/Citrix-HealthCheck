"""The clean-up through the API, on a real database, with a made-up share and made-up servers."""

import json
import threading
import time

import psycopg
import pytest
from test_cleanup_work import NEW, OLD, ROOT, Share, profile
from test_server_kit import ACCOUNT, PASSWORD, kit  # noqa: F401

from app.connect.smb import SmbShare
from app.models import RemoteError

# ruff: noqa: F811

NOBODY = [{"key": "sessions", "value": {"names": [], "unnamed": 0}}]


@pytest.fixture
def farm(kit, monkeypatch):
    monkeypatch.setattr(SmbShare, "check", lambda self, path: None)
    share = Share({"jdoe": profile(), "asmith": profile(NEW), "empty": {"UPM_Profile": {}}})
    share.check = lambda path: None
    share.close = lambda: None
    kit.share = share
    kit.state.cleaner.open_share = lambda credential: share
    kit.remote.answers |= {"ddc1": NOBODY, "ddc2": NOBODY}
    kit.site_id = kit.site(profile_shares=[{"path": ROOT, "engine": "auto"}])
    return kit


def ask(kit, kind="caches", settings=None, **more):
    body = {
        "site_id": kit.site_id,
        "kind": kind,
        "root_path": ROOT,
        "settings": settings or {"caches": ["temp"]},
        "windows": ACCOUNT,
    }
    return kit.client.post("/api/cleanup/preview", json=body | more)


def wait(kit, job_id):
    for _ in range(300):
        job = kit.client.get(f"/api/cleanup/{job_id}").json()
        if job["status"] not in ("previewing", "cleaning"):
            return job
        time.sleep(0.03)
    raise AssertionError("The clean-up did not finish")


def look(kit, **more):
    answer = ask(kit, **more)
    assert answer.status_code == 201, answer.text
    return wait(kit, answer.json()["id"])


def go(kit, job, items=None, **more):
    items = job["ready_ns"] if items is None else items
    body = {
        "items": items,
        "confirm": f"{job['verb']} {len(items)}",
        "windows": ACCOUNT,
        "nobody_signed_in": False,
    }
    return kit.client.post(f"/api/cleanup/{job['id']}/clean", json=body | more)


def test_from_preview_to_result(farm):
    job = look(farm)
    assert (job["status"], job["ready"], job["kept"], len(job["ready_ns"])) == ("ready", 2, 1, 2)
    assert farm.share.changes == []
    one = next(row["n"] for row in job["list"] if row["path"] == "jdoe")
    assert go(farm, job, [one]).status_code == 200
    done = wait(farm, job["id"])
    assert (done["status"], done["done"], done["chosen"], done["freed"]) == ("done", 1, 1, 10)
    assert len(farm.share.changes) == 1 and farm.share.changes[0].startswith("jdoe\\")
    for event in ("previewed", "started", "item", "finished"):
        assert len(farm.events(f"cleanup.{event}")) == 1, event
    assert PASSWORD not in str(farm.sql("SELECT * FROM audit")) + str(farm.sql("SELECT * FROM cleanups"))
    assert go(farm, job).status_code == 409  # one preview, one clean-up
    sheet = farm.client.get(f"/api/cleanup/{job['id']}/csv")
    assert sheet.status_code == 200 and "jdoe" in sheet.text
    assert farm.client.get(f"/api/cleanup?site_id={farm.site_id}").json()[0]["id"] == job["id"]


def test_what_is_refused(farm):
    job = look(farm)
    kept = next(row["n"] for row in job["list"] if row["state"] == "kept")
    assert go(farm, job, [kept]).status_code == 400
    assert go(farm, job, []).status_code in (400, 422)
    assert go(farm, job, confirm="clean 99").status_code == 400
    assert go(farm, job, confirm="").status_code in (400, 422)
    assert go(farm, job, windows=None).status_code == 400
    assert ask(farm, root_path=r"\\other\share").status_code == 400
    assert ask(farm, settings={"caches": ["documents"]}).status_code in (400, 422)
    assert ask(farm, settings={"caches": []}).status_code in (400, 422)
    assert ask(farm, "orphans", {"inactive_days": 5, "action": "delete"}).status_code in (400, 422)
    assert (
        ask(farm, "orphans", {"inactive_days": 90, "action": "archive"}).status_code == 400
    )  # no domain controller
    assert farm.share.changes == []


def test_an_old_preview_is_not_used(farm):
    job = look(farm)
    farm.sql(
        "UPDATE cleanups SET created_at = created_at - interval '25 hours', "
        "previewed_at = previewed_at - interval '25 hours'"
    )
    assert go(farm, job).status_code == 409
    assert farm.share.changes == []


def test_unknown_sessions_need_a_statement(farm):
    farm.remote.answers |= dict.fromkeys(("ddc1", "ddc2"), RemoteError("script", "no"))
    job = look(farm)
    assert job["sessions_known"] is False
    assert go(farm, job).status_code == 400
    assert go(farm, job, nobody_signed_in=True).status_code == 200
    assert wait(farm, job["id"])["done"] == 2
    assert "nobody" in str(farm.events("cleanup.started")[0]["detail"])


def test_a_failure_in_the_middle_is_told(farm):
    job = look(farm)

    def gone(path):
        raise RemoteError("unreachable", "The server went away")

    farm.share.remove_file = gone
    assert go(farm, job).status_code == 200
    done = wait(farm, job["id"])
    assert done["status"] == "failed" and done["message"]
    assert [row["result"] for row in done["list"] if row["chosen"]].count("failed") <= 1


def test_cancel(farm):
    job = look(farm)
    real = farm.share.remove_file

    def slow(path):
        time.sleep(0.4)
        real(path)

    farm.share.remove_file = slow
    assert go(farm, job).status_code == 200
    assert go(farm, job).status_code == 409
    assert ask(farm).status_code == 409  # the same share
    assert farm.client.post(f"/api/cleanup/{job['id']}/cancel").status_code in (200, 202, 204)
    done = wait(farm, job["id"])
    assert done["status"] == "cancelled" and len(farm.share.changes) <= 1
    assert len(farm.events("cleanup.cancelled")) == 1


def test_a_stopped_app_marks_the_job(farm):
    job = look(farm)
    farm.sql("UPDATE cleanups SET status = 'cleaning', started_at = now()")
    farm.sql("UPDATE cleanup_items SET chosen = true, result = 'working' WHERE n = %s", job["ready_ns"][0])
    assert farm.state.cleaner.recover() == 1
    done = wait(farm, job["id"])
    assert done["status"] == "interrupted"
    assert not [row for row in done["list"] if row["result"] == "working"]


def look_for_people_who_left(farm, action):
    def directory(script):
        none = {"enabled": 0, "disabled": 0}
        return [{"key": "forest", "value": {"global_catalog": True, "outside_trusts": 0}}] + [
            {"name": name, **none, "disabled": 1} for name in ("jdoe", "asmith", "empty")
        ]

    farm.remote.answers["dc1"] = directory
    site = farm.client.get(f"/api/sites/{farm.site_id}").json()
    config = site["config"] | {"domain_controller": "dc1"}
    changed = farm.client.put(
        f"/api/sites/{farm.site_id}",
        json={"name": "Main", "kind": "onprem", "config": config, "thresholds": {}},
    )
    assert changed.status_code == 200, changed.text
    return look(farm, kind="orphans", settings={"inactive_days": 90, "action": action})


def test_orphans(farm):
    job = look_for_people_who_left(farm, "archive")
    assert [row["path"] for row in job["list"] if row["state"] == "ready"] == ["jdoe"]
    assert go(farm, job).status_code == 200
    assert wait(farm, job["id"])["done"] == 1
    assert sorted(farm.share.tree) == ["_Archived-profiles", "asmith", "empty"]


@pytest.mark.parametrize(
    ("kind", "settings"),
    [
        ("caches", {"caches": ["temp", "teams"]}),
        ("orphans", {"inactive_days": 90, "action": "delete"}),
        ("containers", {"least_gb": 5}),
    ],
)
def test_the_sample_site(kit, kind, settings):
    kit.site_id = kit.site("demo", "Sample")
    options = kit.client.get(f"/api/cleanup/options?site_id={kit.site_id}").json()
    share = next(k for k in options["kinds"] if k["id"] == kind)["shares"][0]["path"]
    job = look(kit, kind=kind, settings=settings, root_path=share, windows=None)
    assert job["sample"] and job["ready"]
    assert go(kit, job, windows=None).status_code == 200
    done = wait(kit, job["id"])
    assert done["status"] == "done"
    assert done["done"] + done["partly"] + done["skipped"] + done["failed"] == done["chosen"]
    assert kit.remote.calls == []


def test_files_to_download(kit):
    for name in ("redirections.xml", "citrix-profile-exclusions.txt"):
        assert kit.client.get(f"/api/cleanup/files/{name}").status_code == 200
    assert kit.client.get("/api/cleanup/files/other").status_code == 404


def test_one_at_a_time_and_the_site_stays(farm):
    job = look(farm)
    second = farm.site(name="Other", profile_shares=[{"path": r"\\fs9\else", "engine": "auto"}])
    real, go_on = farm.share.remove_file, threading.Event()

    def held(path):
        assert go_on.wait(10)
        real(path)

    farm.share.remove_file = held
    try:
        assert go(farm, job).status_code == 200
        assert ask(farm, site_id=second, root_path=r"\\fs9\else").status_code == 409
        assert farm.client.delete(f"/api/sites/{farm.site_id}").status_code == 409
        assert farm.state.cleaner.recover() == 0  # it is at work, not cut off
        assert farm.client.get(f"/api/cleanup/{job['id']}").json()["stopping"] is False
        farm.client.post(f"/api/cleanup/{job['id']}/cancel")
        assert farm.client.get(f"/api/cleanup/{job['id']}").json()["stopping"] is True
    finally:
        go_on.set()
    assert wait(farm, job["id"])["status"] == "cancelled"


@pytest.mark.parametrize(
    "path", [r"\\FS1.corp.local\Profiles", r"\\fs1\profiles\cpm", r"\\fs1\profiles" + "\\"]
)
def test_the_same_share_in_another_site(farm, path):
    other = farm.site(name="Second", profile_shares=[])
    farm.sql(
        "UPDATE sites SET config = jsonb_set(config, '{profile_shares}', %s::jsonb) WHERE id = %s",
        json.dumps([{"path": path, "engine": "auto"}]),
        other,
    )
    job = look(farm)
    assert job["sessions_known"] is False and "Second" in str(job["notes"])


def test_a_share_with_a_like_name_is_another_share(farm):
    farm.site(name="Second", profile_shares=[{"path": r"\\fs1\profiles2", "engine": "auto"}])
    assert look(farm)["sessions_known"] is True


def test_what_was_removed_before_a_failure_is_told(farm):
    farm.share.tree["jdoe"] = profile(**{"a.tmp": (10, OLD), "b.tmp": (7, OLD)})
    job = look(farm)
    one = next(row["n"] for row in job["list"] if row["path"] == "jdoe")
    real = farm.share.remove_file

    def fails_later(path):
        if farm.share.changes:
            raise RemoteError("unreachable", "The server went away")
        real(path)

    farm.share.remove_file = fails_later
    go(farm, job, [one])
    done = wait(farm, job["id"])
    row = next(row for row in done["list"] if row["n"] == one)
    assert (done["status"], row["result"]) == ("failed", "partly")
    assert row["freed"] in (7, 10) and "went away" in row["result_text"]


def broken(monkeypatch, farm, times, only):
    """The database refuses this many of the writes whose statement has a certain text."""
    left = [times]
    cleaner = farm.state.cleaner
    real = getattr(cleaner, only)

    def write(*args, **more):
        if left[0]:
            left[0] -= 1
            raise psycopg.OperationalError("away")
        return real(*args, **more)

    monkeypatch.setattr(cleaner, only, write)
    monkeypatch.setattr("app.cleanup.SAVE_WAITS", (0, 0))
    monkeypatch.setattr("app.cleanup.FINISH_WAITS", (0, 0))


@pytest.mark.parametrize("times", [1, 2])
def test_a_database_that_is_away_for_a_moment(farm, monkeypatch, times):
    job = look(farm)
    broken(monkeypatch, farm, times, "_put_result")
    go(farm, job)
    done = wait(farm, job["id"])
    results = [row["result"] for row in done["list"] if row["chosen"]]
    assert done["status"] == ("done" if times == 1 else "failed")
    assert results.count("done") == (2 if times == 1 else 1)  # what was done is known in both cases
    assert len(farm.events("cleanup.item")) == results.count("done")


def test_an_end_that_could_not_be_saved_is_saved_later(farm, monkeypatch):
    job = look(farm)
    broken(monkeypatch, farm, 4, "_put_result")  # both tries of the item, and both of the end
    go(farm, job)
    cleaner = farm.state.cleaner
    for _ in range(200):
        if cleaner._owed:
            break
        time.sleep(0.03)
    assert (
        farm.client.delete(f"/api/sites/{farm.site_id}").status_code == 409
    )  # its audit lines are still to come
    assert cleaner.recover() == 0  # it saves the true end, and does not call it cut off
    done = wait(farm, job["id"])
    assert not cleaner.busy(farm.site_id)
    assert done["status"] == "failed" and not cleaner._owed
    assert [row["result"] for row in done["list"]].count("done") == 1
    assert len(farm.events("cleanup.finished")) == 1


def test_a_cut_off_is_in_the_audit_trail(farm):
    job = look(farm)
    farm.sql("UPDATE cleanups SET status = 'cleaning', started_at = now()")
    farm.sql("UPDATE cleanup_items SET chosen = true, result = 'working' WHERE n = %s", job["ready_ns"][0])
    farm.sql(
        "UPDATE cleanup_items SET chosen = true, result = 'done', freed = 42 WHERE n = %s", job["ready_ns"][1]
    )
    assert farm.state.cleaner.recover(restart=True) == 1
    assert farm.state.cleaner.recover() == 0
    assert len(farm.events("cleanup.item")) == 1
    detail = farm.events("cleanup.finished")[0]["detail"]
    assert detail["results"] == {"done": 1, "failed": 1} and detail["freed_bytes"] == 42
    assert wait(farm, job["id"])["message"] == "The app stopped"


def test_a_preview_that_is_gone_removes_nothing(farm):
    job = look(farm)
    cleaner = farm.state.cleaner
    real = cleaner._mark

    def gone(job_id, n):
        farm.sql("DELETE FROM cleanups WHERE id = %s", job_id)
        real(job_id, n)

    cleaner._mark = gone
    go(farm, job)
    for _ in range(200):
        if not cleaner.busy(farm.site_id):
            break
        time.sleep(0.03)
    assert farm.share.changes == []


def test_how_long_a_preview_is_good(farm):
    job = look(farm)
    assert job["good_until"] and job["expired"] is False
    farm.sql("UPDATE cleanups SET previewed_at = previewed_at - interval '25 hours'")
    assert farm.client.get(f"/api/cleanup/{job['id']}").json()["expired"] is True


def test_names_that_mean_nobody_stop_a_clean_up_that_began_at_night(farm):
    """At the preview nobody was signed in, so it could not show that the folders are not named after accounts."""
    farm.share.tree = {"100234": profile(), "100235": profile()}
    job = look(farm)
    assert job["sessions_known"] is True
    signed_in = [{"key": "sessions", "value": {"names": ["CORP\\jdoe"], "unnamed": 0}}]
    farm.remote.answers |= {"ddc1": signed_in, "ddc2": signed_in}
    go(farm, job, job["ready_ns"][:1])
    done = wait(farm, job["id"])
    assert done["status"] == "failed" and "no folder here has the name" in done["message"]
    assert farm.share.changes == []


def test_one_chosen_folder_is_compared_with_the_whole_preview(farm):
    job = look(farm)
    signed_in = [{"key": "sessions", "value": {"names": ["CORP\\asmith"], "unnamed": 0}}]
    farm.remote.answers |= {"ddc1": signed_in, "ddc2": signed_in}
    go(farm, job, [row["n"] for row in job["list"] if row["path"] == "jdoe"])
    assert wait(farm, job["id"])["status"] == "done"
    assert farm.share.changes


@pytest.mark.parametrize("action", ["archive", "delete"])
def test_a_move_whose_answer_was_lost_says_where_to_look(farm, action):
    job = look_for_people_who_left(farm, action)
    real = farm.share.move

    def answer_is_lost(path, target):
        real(path, target)
        raise RemoteError("unreachable", "The server went away")

    farm.share.move = answer_is_lost
    go(farm, job)
    done = wait(farm, job["id"])
    row = next(row for row in done["list"] if row["path"] == "jdoe")
    place = next(iter(farm.share.tree["_Archived-profiles"]))
    assert (done["status"], row["result"]) == ("failed", "failed")
    assert f"It may have been moved to _Archived-profiles\\{place}. Look there" in row["result_text"]
    assert farm.events("cleanup.item")[0]["detail"]["text"] == row["result_text"]
