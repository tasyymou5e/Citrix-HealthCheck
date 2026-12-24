"""The rules of the profile clean-up, on a made-up share and with made-up answers of the servers."""

from datetime import UTC, datetime, timedelta

import pytest

from app import cleanup_work as work
from app.connect.smb import Entry
from app.connect.smb_clean import InUse, NotEmpty
from app.models import RemoteError, SignInRefused, Site

ROOT = r"\\fs1\profiles"
TEMP = r"UPM_Profile\AppData\Local\Temp"
OLD = datetime.now(UTC) - timedelta(days=400)
NEW = datetime.now(UTC) - timedelta(days=2)


class Share:
    """tree: dicts are folders, (size, time) files, 'link' a linked folder, 'busy' an open file, an exception
    an unreadable folder. Everything that changes it is written down."""

    def __init__(self, tree):
        self.tree, self.changes = tree, []

    def at(self, path):
        here = self.tree
        for part in [p for p in path[len(ROOT) :].split("\\") if p]:
            assert here != "link", f"went through a link: {path}"
            here = here[part]
        return here

    def entry(self, name, item):
        size, when = item if isinstance(item, tuple) else (0, OLD)
        return Entry(name, not isinstance(item, tuple) and item != "busy", item == "link", size, when)

    def scan(self, path, root=False):
        here = self.at(path)
        if isinstance(here, Exception):
            raise here
        assert here != "link", f"listed a link: {path}"
        yield from [self.entry(name, item) for name, item in here.items()]

    def look(self, folder, name, root=False):
        here = self.at(folder)
        return self.entry(name, here[name]) if name in here else None

    def _take(self, path):
        folder, _, name = path.rpartition("\\")
        return self.at(folder), name

    def remove_file(self, path):
        here, name = self._take(path)
        if here[name] == "busy":
            raise InUse
        self.changes.append(path[len(ROOT) + 1 :])
        del here[name]

    def remove_folder(self, path):
        here, name = self._take(path)
        if here[name] and here[name] != "link":
            raise NotEmpty
        self.changes.append(path[len(ROOT) + 1 :])
        del here[name]

    def make_folder(self, path):
        here, name = self._take(path)
        here[name] = {}

    def move(self, path, target):
        here, name = self._take(path)
        if "'busy'" in repr(here[name]):
            raise InUse
        there, new = self._take(target)
        there[new] = here.pop(name)
        self.changes.append((path[len(ROOT) + 1 :], target[len(ROOT) + 1 :]))


class Shell:
    def __init__(self, sessions=(), accounts=None, containers=(), **forest):
        self.sessions, self.accounts, self.containers = list(sessions), accounts or {}, containers
        self.forest = {"global_catalog": True, "outside_trusts": 0} | forest
        self.calls = []

    def run(self, host, script, params=None, timeout=60):
        self.calls.append((host, script, params))
        answer = {
            "clean_sessions": self.sessions,
            "clean_accounts": self.accounts,
            "clean_containers": self.containers,
        }[script]
        if isinstance(answer, Exception):
            raise answer
        if script == "clean_sessions":
            return [{"key": "sessions", "value": {"names": answer, "unnamed": 0}}]
        if script == "clean_containers":
            return list(answer)
        none = {"enabled": 0, "disabled": 0}
        return [{"key": "forest", "value": self.forest}] + [
            {"name": n, **none, **({answer[n]: 1} if n in answer else {})} for n in params["names"]
        ]


def job(tree=None, shell=None, *, nobody=False, controllers=("ddc1",), **settings):
    config = {"controllers": list(controllers), "domain_controller": "dc1"}
    site = Site(1, "Test", "onprem", config, {})
    basic = {"caches": list(work.CACHES), "inactive_days": 90, "action": "archive", "least_gb": 5}
    made = work.Job(
        site, ROOT, "auto", basic | settings, Share(tree or {}), shell or Shell(), nobody_signed_in=nobody
    )
    made.sessions.read()
    return made


def nest(path, item):
    for part in reversed(path.split("\\")):
        item = {part: item}
    return item


def profile(when=OLD, **temp):
    made = nest(TEMP, temp or {"a.tmp": (10, when)})
    made["UPM_Profile"]["Documents"] = {"letter.docx": (99, when)}
    return made


def previews(kind, made):
    return {item.path: item for item in work.KINDS[kind].preview(made)}


def clean(kind, made, path):
    return work.KINDS[kind].clean(made, work.Item(path, path, "ready", ""))


# Caches
def test_only_what_is_in_cache_folders_goes():
    tree = {"jdoe": profile(sub={"b.tmp": (5, NEW)}, **{"a.tmp": (10, OLD)})}
    made = job(tree)
    found = previews("caches", made)["jdoe"]
    assert (found.state, found.bytes, found.files) == ("ready", 15, 2)
    assert made.share.changes == []
    result = clean("caches", made, "jdoe")
    assert (result.outcome, result.freed) == ("done", 15)
    assert tree["jdoe"] == {
        "UPM_Profile": {"AppData": {"Local": {"Temp": {}}}, "Documents": {"letter.docx": (99, OLD)}}
    }


def test_a_link_in_a_cache_stays_and_is_not_entered():
    tree = {"jdoe": profile(**{"away": "link", "a.tmp": (1, OLD)})}
    assert clean("caches", job(tree), "jdoe").outcome == "done"
    assert tree["jdoe"]["UPM_Profile"]["AppData"]["Local"]["Temp"] == {"away": "link"}


@pytest.mark.parametrize(
    "tree",
    [
        {"jdoe": "link"},
        {"jdoe": {"UPM_Profile": "link"}},
        {"jdoe": {"UPM_Profile": {"AppData": "link"}}},
        {"jdoe": nest(TEMP, "link")},
        {},
    ],
)
def test_a_link_on_the_way_is_never_passed(tree):
    made = job(tree)
    assert all(item.state != "ready" for item in previews("caches", made).values())
    clean("caches", made, "jdoe")
    assert made.share.changes == []


def test_a_file_in_use_stays():
    tree = {"jdoe": profile(**{"open.tmp": "busy", "a.tmp": (7, OLD)})}
    result = clean("caches", job(tree), "jdoe")
    assert (result.outcome, result.freed) == ("partly", 7)
    assert "1 in use" in result.text


@pytest.mark.parametrize("name", ["CORP\\jdoe", "JDoe", "jdoe@corp.local"])
@pytest.mark.parametrize("folder", ["jdoe", "jdoe.CORP", "CORP.jdoe", "jdoe.V6"])
def test_a_signed_in_person_is_left_alone(name, folder):
    made = job({folder: profile()}, Shell([name]))
    for kind in ("caches", "orphans"):
        assert previews(kind, made)[folder].reason == work.SIGNED_IN
        assert clean(kind, made, folder).outcome == "skipped"
    assert made.share.changes == []


def test_a_sign_in_after_the_preview_counts():
    made = job({"jdoe": profile()})
    assert previews("caches", made)["jdoe"].state == "ready"
    made.shell.sessions = ["CORP\\jdoe"]
    made.sessions._read_at -= work.SESSION_SECONDS + 1
    assert clean("caches", made, "jdoe").outcome == "skipped"
    assert made.share.changes == []


@pytest.mark.parametrize("controllers", [("ddc1",), ()])
@pytest.mark.parametrize("kind", ["caches", "orphans", "containers"])
def test_unknown_sessions_stop_the_job(kind, controllers):
    shell = Shell()
    shell.sessions = RemoteError("unreachable", "gone")
    made = job({"jdoe": profile()}, shell, controllers=controllers)
    with pytest.raises(work.Stopped):
        clean(kind, made, "jdoe")
    assert made.share.changes == []


def test_a_person_can_say_that_nobody_is_signed_in():
    made = job({"jdoe": profile()}, controllers=(), nobody=True)
    assert clean("caches", made, "jdoe").outcome == "done"


def test_a_named_session_protects_even_when_a_person_said_nobody():
    shell = Shell(["CORP\\jdoe"])
    normal = shell.run

    def some_unnamed(host, script, params=None, timeout=60):
        rows = normal(host, script, params, timeout)
        if script == "clean_sessions":
            rows[0]["value"]["unnamed"] = 3
        return rows

    shell.run = some_unnamed
    made = job({"jdoe": profile()}, shell, nobody=True)
    assert not made.sessions.known
    assert clean("caches", made, "jdoe").outcome == "skipped"


def test_a_lost_server_stops_the_job():
    made = job({"jdoe": profile()})

    def gone(path):
        raise RemoteError("unreachable", "gone")

    made.share.remove_file = gone
    with pytest.raises(RemoteError):
        clean("caches", made, "jdoe")


# Orphans
def people(**when):
    return {name: profile(time) for name, time in when.items()}


ACCOUNTS = {"works": "enabled", "left": "disabled", "recent": "disabled"}
FOLK = {"works": OLD, "left": OLD, "recent": NEW, "gone": OLD}


def test_who_may_go():
    found = previews("orphans", job(people(**FOLK), Shell(accounts=ACCOUNTS)))
    assert {name: item.state for name, item in found.items()} == {
        "works": "kept",
        "left": "ready",
        "recent": "kept",
        "gone": "ready",
    }


@pytest.mark.parametrize(
    "forest", [{"global_catalog": False}, {"outside_trusts": 1}, {"outside_trusts": None}]
)
def test_no_account_means_nothing_when_not_all_was_searched(forest):
    made = job(people(**FOLK), Shell(accounts=ACCOUNTS, **forest))
    found = previews("orphans", made)
    assert (found["gone"].state, found["left"].state) == ("unknown", "unknown")
    assert made.notes
    assert clean("orphans", made, "gone").outcome == "skipped"


def test_folder_names_that_are_not_accounts_offer_nothing():
    folk = {"a1": OLD, "a2": OLD, "a3": OLD, "works": OLD}
    found = previews("orphans", job(people(**folk), Shell(accounts=ACCOUNTS)))
    assert not [item for item in found.values() if item.state == "ready"]


def test_an_unreadable_part_is_not_offered():
    tree = people(left=OLD, works=OLD)
    tree["left"]["UPM_Profile"]["Secret"] = RemoteError("denied", "Access denied")
    made = job(tree, Shell(accounts=ACCOUNTS))
    assert previews("orphans", made)["left"].state == "unknown"
    assert clean("orphans", made, "left").outcome == "skipped"


def test_archive_moves_and_frees_nothing():
    made = job(people(left=OLD), Shell(accounts=ACCOUNTS))
    result = clean("orphans", made, "left")
    assert (result.outcome, result.freed) == ("done", 0)
    assert list(made.share.tree) == [work.ARCHIVE]
    assert next(iter(made.share.tree[work.ARCHIVE])).startswith("left__")
    assert previews("orphans", made) == {}  # an archived profile is not offered again


def test_an_archive_that_is_a_link_is_refused():
    tree = people(left=OLD) | {work.ARCHIVE: "link"}
    made = job(tree, Shell(accounts=ACCOUNTS))
    assert clean("orphans", made, "left").outcome == "failed"
    assert made.share.changes == []


def test_delete_takes_all_of_one_profile_and_only_that():
    tree = people(left=OLD, works=OLD)
    tree["left"]["UPM_Profile"]["away"] = "link"
    result = clean("orphans", job(tree, Shell(accounts=ACCOUNTS), action="delete"), "left")
    assert (result.outcome, result.freed) == ("done", 109)
    assert tree == {"works": profile(OLD), work.ARCHIVE: {}}


@pytest.mark.parametrize("action", ["archive", "delete"])
def test_a_profile_with_an_open_file_is_not_touched(action):
    tree = people(left=OLD)
    tree["left"]["UPM_Profile"]["open.dat"] = "busy"
    made = job(tree, Shell(accounts=ACCOUNTS), action=action)
    assert clean("orphans", made, "left").outcome == "skipped"
    assert made.share.changes == []


def test_what_could_not_be_deleted_is_named():
    made = job(people(left=OLD), Shell(accounts=ACCOUNTS), action="delete")

    def denied(path):
        raise RemoteError("denied", "Access denied")

    made.share.remove_file = denied
    result = clean("orphans", made, "left")
    assert result.outcome == "partly" and work.ARCHIVE in result.text


@pytest.mark.parametrize("change", ["enabled", "recent"])
def test_a_person_who_came_back_is_left_alone(change):
    made = job(people(left=OLD), Shell(accounts=dict(ACCOUNTS)), action="delete")
    assert previews("orphans", made)["left"].state == "ready"
    if change == "enabled":
        made.shell.accounts["left"] = "enabled"
    else:
        made.share.tree["left"]["UPM_Profile"]["new.txt"] = (1, NEW)
    assert clean("orphans", made, "left").outcome == "skipped"
    assert made.share.changes == []


# Containers
def row(file, **more):
    return {"file": file, "bytes": 9 * work.GB, "modified": OLD.isoformat(), "hindrance": ""} | more


def test_containers_that_may_be_shrunk():
    rows = [
        row(r"a\Profile_a.vhdx"),
        row(r"b\Profile_b.vhdx", hindrance="in_use"),
        row(r"c\Profile_c.vhdx", bytes=1),
        row(r"d\Profile_d.vhdx", error="no"),
        row(r"S-1-5-21-1-2-3-4_eve\Profile_eve.vhdx"),
        {"unreadable": "z"},
        {"finished": True},
    ]
    found = previews("containers", job(shell=Shell(["CORP\\eve"], containers=rows)))
    assert [item.state for item in found.values()] == ["ready", "kept", "kept", "unknown", "kept", "unknown"]


def test_an_incomplete_list_is_an_error():
    with pytest.raises(RemoteError, match="not complete"):
        previews("containers", job(shell=Shell(containers=[row("a.vhdx")])))


def compacted(**more):
    done = {"outcome": "finished", "before": 9 * work.GB, "after": 4 * work.GB, "code": 0, "attached": False}
    return job(shell=Shell(containers=[done | more]))


def test_shrinking():
    result = clean("containers", compacted(), r"a\Profile_a.vhdx")
    assert (result.outcome, result.freed) == ("done", 5 * work.GB)
    assert clean("containers", compacted(code=5), "a.vhdx").outcome == "failed"
    assert clean("containers", compacted(outcome="in_use"), "a.vhdx").outcome == "skipped"
    with pytest.raises(work.Stopped, match="still attached"):
        clean("containers", compacted(attached=True), "a.vhdx")


def test_a_sid_of_a_disabled_account_is_sure_even_when_not_all_was_searched():
    sid = "S-1-5-21-1-2-3-1104"
    accounts = {sid: "disabled", "left": "disabled"}
    found = previews(
        "orphans", job(people(**{f"{sid}_left": OLD}), Shell(accounts=accounts, outside_trusts=1))
    )
    assert [item.state for item in found.values()] == ["ready"]


def test_folders_that_match_nobody_who_is_signed_in_say_nothing():
    made = job(people(e1001=OLD, e1002=OLD), Shell(["CORP\\jdoe"]))
    assert made.sessions.known
    previews("caches", made)
    assert not made.sessions.known and "no folder here" in made.sessions.why


def test_another_site_with_the_same_share_makes_sessions_unknown():
    made = job({"jdoe": profile()}, Shell())
    made.elsewhere = "Second farm"
    made.sessions.read()
    assert not made.sessions.known and "Second farm" in made.sessions.why
    with pytest.raises(work.Stopped):
        clean("caches", made, "jdoe")


@pytest.mark.parametrize(("frees", "text"), [(2, "not attached there any more"), (9, "still attached")])
def test_a_lost_answer_while_shrinking(monkeypatch, frees, text):
    monkeypatch.setattr(work, "DETACH_WAITS", (0, 0, 0))
    made, seen = job(shell=Shell()), []
    normal = made.shell.run

    def run(host, script, params=None, timeout=60):
        if script != "clean_containers":
            return normal(host, script, params, timeout)
        seen.append((params["action"], made.hold))
        if params["action"] == "compact" or len(seen) <= frees:
            raise RemoteError("timeout", "No answer")
        return [{"attached": False}]

    made.shell.run = run
    with pytest.raises(work.Stopped, match=text):
        clean("containers", made, r"a\Profile_a.vhdx")
    assert seen[0] == ("compact", True) and all(hold for _, hold in seen)
    assert len(seen) == (3 if frees == 2 else 4)
    assert not made.hold


def test_a_container_that_took_too_long():
    result = clean("containers", compacted(code=None), "a.vhdx")
    assert result.outcome == "failed" and "Stopped after" in result.text


@pytest.mark.parametrize(
    ("err", "tries"),
    [(RemoteError("auth", "Refused"), 1), (SignInRefused("Refused."), 1), (RemoteError("denied", "No"), 4)],
)
def test_a_refusal_while_shrinking_tells_to_look_at_the_disk(monkeypatch, err, tries):
    """The server may still be at work on it. A refused account is not sent again, because that could lock it."""
    monkeypatch.setattr(work, "DETACH_WAITS", (0, 0, 0))
    made = job(shell=Shell(containers=err))
    with pytest.raises(work.Stopped, match="Look on fs1 whether the container is still attached"):
        clean("containers", made, r"a\Profile_a.vhdx")
    assert [script for _, script, _ in made.shell.calls].count("clean_containers") == tries


def test_a_refusal_while_detaching_keeps_the_warning(monkeypatch):
    monkeypatch.setattr(work, "DETACH_WAITS", (0, 0, 0))
    made = job()
    normal = made.shell.run

    def run(host, script, params=None, timeout=60):
        if script != "clean_containers":
            return normal(host, script, params, timeout)
        raise (
            RemoteError("timeout", "No answer") if params["action"] == "compact" else SignInRefused("Refused")
        )

    made.shell.run = run
    with pytest.raises(work.Stopped, match="still attached"):
        clean("containers", made, "a.vhdx")


@pytest.mark.parametrize("kind", ["caches", "orphans"])
def test_a_folder_that_cannot_be_read_any_more_is_told(kind):
    result = clean(kind, job({"jdoe": RemoteError("denied", "Access denied")}), "jdoe")
    assert (result.outcome, result.text) == ("failed", "Could not be read: Access denied")
