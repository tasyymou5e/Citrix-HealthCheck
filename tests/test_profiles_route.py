"""GET /api/profiles, its CSV file and the breakdown of one profile."""

import csv
import io
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from test_profiles_scan import FakeShare
from test_server_kit import ACCOUNT, PASSWORD, kit  # noqa: F401

from app.models import RemoteError
from app.packs import profiles as pack
from app.packs.profiles import GB
from app.routes import profiles

# ruff: noqa: F811
ROOT = r"\\fs1\profiles"
NOW = datetime(2026, 12, 1, tzinfo=UTC)


def add_run(kit, site):
    run = uuid.uuid4()
    kit.sql(
        "INSERT INTO runs (id, site_id, site_name, site_kind, packs, trigger, status)"
        " VALUES (%s, %s, 'Main', 'onprem', '{profiles}', 'manual', 'done')",
        run,
        site,
    )
    return run


def add(kit, site, run, folder, size, at=NOW, **values):
    row = {"username": folder, "engine": "CPM", "last_write": at - timedelta(days=1), "flags": []} | values
    kit.sql(
        "INSERT INTO profiles (run_id, site_id, root_path, folder, username, engine, size_bytes, file_count,"
        " last_write, flags, scanned_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, %s, %s, %s)",
        *(run, site, ROOT, folder, row["username"], row["engine"], size, row["last_write"], row["flags"], at),
    )


@pytest.fixture
def filled(kit):
    site = kit.site()
    first, second = add_run(kit, site), add_run(kit, site)
    add(kit, site, first, "ann", 10 * GB, NOW - timedelta(days=7))
    add(kit, site, second, "ann", 14 * GB)
    add(kit, site, second, "bob", 20 * GB, last_write=NOW - timedelta(days=100))
    add(kit, site, second, "bob.vhdx", 1, username="BOB", engine="FSLogix")
    add(kit, site, second, "cy", None, engine="Unknown", flags=["Incomplete"], last_write=None)
    add(kit, site, second, "=cmd()", 2, username="=HYPERLINK(1)")
    add(kit, site, second, "tab", 3, username="\t=1+1")
    kit.sql(
        "INSERT INTO results (run_id, pack, check_id, entity, status, text) VALUES (%s, 'profiles', 'PRO-09', %s,"
        " 'warning', 'x')",
        second,
        rf"ann|{ROOT}\ann",
    )
    return site, second


def read(kit, run, **query):
    answer = kit.client.get("/api/profiles", params={"run_id": str(run), **query})
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_the_table(kit, filled):
    _, run = filled
    body = read(kit, run)
    rows = {r["folder"]: r for r in body["rows"]}
    assert (body["total"], body["hidden"], body["unread"], body["users"]) == (6, 0, 1, 5)
    assert [r["folder"] for r in body["rows"]][:2] == ["bob", "ann"] and body["rows"][-1]["folder"] == "cy"
    assert rows["ann"]["growth_bytes"] == 4 * GB and rows["bob"]["growth_bytes"] is None
    assert rows["ann"]["issues"] == ["cache"]
    assert rows["bob"]["issues"] == ["too_large", "stale", "duplicate"]
    assert rows["bob"]["days_since_last_write"] == 100
    assert rows["cy"]["size_bytes"] is None and rows["cy"]["issues"] == ["incomplete", "unknown_engine"]


@pytest.mark.parametrize(
    ("query", "folders", "hidden"),
    [
        ({"issue": "too_large"}, ["bob"], 5),
        ({"issue": "duplicate", "sort": "user"}, ["bob", "bob.vhdx"], 4),
        ({"issue": "any", "sort": "folder"}, ["ann", "bob", "bob.vhdx", "cy"], 2),
        ({"sort": "growth", "limit": 1}, ["ann"], 5),
        ({"sort": "age", "limit": 1}, ["bob"], 5),
        ({"search": "ANN"}, ["ann"], 5),
        ({"sort": "engine", "limit": 1, "issue": "unknown_engine"}, ["cy"], 5),
    ],
)
def test_sorting_filtering_and_hidden_rows(kit, filled, query, folders, hidden):
    body = read(kit, filled[1], **query)
    assert ([r["folder"] for r in body["rows"]], body["hidden"]) == (folders, hidden)


def test_the_limits_of_the_site_are_used(kit, filled):
    site, run = filled
    kit.sql("UPDATE sites SET thresholds = '{\"profile_size_warning_gb\": 50}' WHERE id = %s", site)
    assert read(kit, run, issue="too_large")["rows"] == []


def test_a_run_without_profiles_and_wrong_requests(kit):
    assert read(kit, add_run(kit, kit.site()))["rows"] == []
    for query, status in (
        ({"run_id": str(uuid.uuid4())}, 404),
        ({"run_id": "x"}, 422),
        ({"run_id": str(uuid.uuid4()), "sort": "x"}, 422),
    ):
        answer = kit.client.get("/api/profiles", params=query)
        assert answer.status_code == status and answer.json()["message"]


def test_the_csv_file_is_safe_and_audited(kit, filled):
    _, run = filled
    answer = kit.client.get("/api/profiles.csv", params={"run_id": str(run)})
    assert answer.status_code == 200 and "attachment" in answer.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(answer.content.decode("utf-8-sig"))))
    assert len(rows) == 6
    users = {r["user"] for r in rows}
    assert "'=HYPERLINK(1)" in users and "'\t=1+1" in users
    assert not [c for r in rows for c in r.values() if c[:1] in ("=", "+", "@", "\t")]
    ann = next(r for r in rows if r["user"] == "ann")
    assert (ann["size_gb"], ann["growth_bytes"], ann["issues"]) == ("14.0", str(4 * GB), "Large caches")
    [event] = kit.events("report.downloaded")
    assert event["detail"]["rows"] == 6


def test_a_profile_without_a_user_name(kit, filled):
    site, run = filled
    add(kit, site, run, "lost1", 5, username=None, engine="CPM")
    add(kit, site, run, "lost2", 6, username=None, engine="FSLogix")
    for sort in ("size", "growth", "age", "user", "folder", "engine"):
        body = read(kit, run, sort=sort)
        assert (body["total"], body["users"]) == (8, 5)
    rows = {r["folder"]: r for r in body["rows"]}
    assert rows["lost1"]["user"] is None and rows["lost1"]["issues"] == []
    assert [r["folder"] for r in read(kit, run, sort="user")["rows"]][-2:] == ["lost1", "lost2"]
    assert read(kit, run, search="none")["rows"] == []
    answer = kit.client.get("/api/profiles.csv", params={"run_id": str(run)})
    lost = [
        r for r in csv.DictReader(io.StringIO(answer.content.decode("utf-8-sig"))) if "lost" in r["folder"]
    ]
    assert [r["user"] for r in lost] == ["", ""]


# A whole run -----------------------------------------------------------------
def test_a_whole_run_reads_stores_and_compares(kit, monkeypatch):
    """The real checks in the real run engine. Only the file server and Citrix Monitor are made up."""
    [real] = pack.PACKS
    kit.catalog.packs["profiles"] = real
    kit.catalog.checks.update({c.id: c for c in pack.CHECKS})
    tree = {
        "ann": {"UPM_Profile": {"a": 100}},
        "bob": RemoteError("denied", "Access denied"),
        "S-1-5-21-1-2-3-1001_ann": {"Profile_ann.vhdx": 7},
    }

    class Files:
        def __init__(self, credential):
            assert credential.password.reveal() == PASSWORD

        def check(self, path):
            pass

        def scan(self, path, root=False):
            return FakeShare(tree, ROOT).scan(path, root)

        def close(self):
            pass

    monkeypatch.setattr("app.connect.smb.SmbShare", Files)
    monkeypatch.setattr(pack, "SmbShare", Files)
    start = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    session = {"StartDate": start, "User": {"UserName": "ANN"}, "Machine": None}
    monkeypatch.setattr(pack, "reader", lambda ctx: lambda query: [session])
    site = with_share(kit)

    def results(run):
        rows = kit.sql("SELECT check_id, entity, status, text FROM results WHERE run_id = %s", run["id"])
        found = {(r["check_id"], r["entity"]): r for r in rows}
        assert len(found) == len(rows) and {r["check_id"] for r in rows} == set(pack.IDS)
        return found

    first = kit.run(site, ("profiles",))
    assert first["status"] == "done_with_unknowns", first
    found = results(first)
    ann = rf"ann|{ROOT}\ann"
    assert found["PRO-03", ann]["status"] == "ok"
    assert found["PRO-12", "ann"]["status"] == "warning"
    assert found["PRO-03", rf"bob|{ROOT}\bob"]["status"] == "unknown"
    assert found["PRO-07", ROOT]["status"] == "unknown"
    assert found["PRO-08", "ann"]["text"].startswith("Delivery group not reported, last session started")
    assert "No session in the last 30 days" in found["PRO-08", "bob"]["text"]
    assert found["PRO-10", "All profiles"]["status"] == "not_applicable"

    tree["ann"] = {"UPM_Profile": {"a": 100, "b": 2048}}
    second = kit.run(site, ("profiles",))
    change = results(second)["PRO-10", ann]
    assert change["status"] == "info" and change["text"].startswith("+2 KB since")
    rows = {r["folder"]: r for r in read(kit, second["id"])["rows"]}
    assert (len(rows), rows["ann"]["size_bytes"], rows["ann"]["growth_bytes"]) == (3, 2148, 2048)
    assert rows["bob"]["size_bytes"] is None and rows["bob"]["issues"] == ["incomplete", "unknown_engine"]


# Breakdown -----------------------------------------------------------------
@pytest.fixture
def share(kit, monkeypatch):
    """The file server. `share.error` is what the sign-in answers."""

    class Share:
        error = None
        checked: list = []
        tree = {"jane": {"UPM_Profile": {"Docs": {"d": 9}}}}

        def __init__(self, credential):
            assert credential.password.reveal() == PASSWORD

        def check(self, path):
            Share.checked.append(path)
            if Share.error:
                raise Share.error

        def scan(self, path, root=False):
            return FakeShare(Share.tree, ROOT).scan(path, root)

        def close(self):
            pass

    Share.checked = []
    monkeypatch.setattr("app.connect.smb.SmbShare", Share)
    monkeypatch.setattr(profiles, "SmbShare", Share)
    return Share


def ask(kit, site, folder="jane", root=ROOT, windows=ACCOUNT):
    body = {"site_id": site, "root_path": root, "folder": folder, "windows": windows}
    return kit.client.post("/api/profiles/breakdown", json=body)


def with_share(kit):
    return kit.site(profile_shares=[{"path": ROOT, "engine": "auto"}])


def test_the_largest_folders(kit, share):
    answer = ask(kit, with_share(kit), root=ROOT.upper())
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["folders"] == [{"folder": r"UPM_Profile\Docs", "bytes": 9}] and body["complete"]
    assert share.checked == [ROOT] and not kit.remote.calls  # only the file server is asked
    [event] = kit.events("profile.read")
    assert event["detail"] == {"root_path": ROOT, "folder": "jane"} and PASSWORD not in str(event)


@pytest.mark.parametrize(
    ("folder", "root"),
    [
        ("..", ROOT),
        (r"jane\..\..\other", ROOT),
        (r"jane\. .", ROOT),
        ("\\jane", ROOT),
        ("jane/../x", ROOT),
        ("ja\0ne", ROOT),
        ("jane:stream", ROOT),
        ("Profile_jane.vhdx", ROOT),
        ("jane", r"\\evil\share"),
        ("jane", ROOT + r"\jane"),
    ],
)
def test_nothing_outside_the_share_is_read(kit, share, folder, root):
    answer = ask(kit, with_share(kit), folder, root)
    assert answer.status_code == 400 and answer.json()["message"]
    assert not share.checked


def test_a_refused_password_is_counted(kit, share):
    share.error = RemoteError("auth", "Refused")
    answer = ask(kit, with_share(kit))
    assert answer.status_code >= 400 and "refused" in answer.json()["message"]
    assert len(kit.sql("SELECT * FROM logon_refusals")) == 1


def test_a_folder_that_cannot_be_read(kit, share):
    share.tree = {"jane": RemoteError("denied", "Access denied")}
    answer = ask(kit, with_share(kit))
    assert answer.status_code == 400 and "Access denied" in answer.json()["message"]


def test_only_two_at_a_time(kit, share):
    site = with_share(kit)
    assert profiles._reading.acquire(blocking=False) and profiles._reading.acquire(blocking=False)
    try:
        assert "already" in ask(kit, site).json()["message"]
    finally:
        profiles._reading.release(2)
    assert ask(kit, site).status_code == 200
