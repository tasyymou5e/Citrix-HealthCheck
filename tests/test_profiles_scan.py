"""The walk over a profile share, with a made-up share instead of SMB."""

from datetime import UTC, datetime, timedelta

import pytest

from app.connect.smb import Entry
from app.models import RemoteError
from app.packs.profiles_scan import CPM, FSLOGIX, OFFICE, UNKNOWN, Scanner, ShareLost, resolve_profile_user

ROOT = r"\\fs1\profiles"
SID = "S-1-5-21-1-2-3-1001"
NOW = datetime(2026, 12, 1, tzinfo=UTC)
MB = 1024**2


class FakeShare:
    """tree: nested dicts are folders, numbers are file sizes, 'link' a junction, an exception an unreadable folder."""

    def __init__(self, tree, root=ROOT):
        self.tree, self.root = tree, root
        self.listed = []
        self.closed = False

    def scan(self, path, root=False):
        self.listed.append(path)
        here = self.tree
        for part in [p for p in path[len(self.root) :].split("\\") if p]:
            here = here[part]
        if isinstance(here, Exception):
            raise here
        for name, item in here.items():
            if name == "!":
                raise item
            size = item if isinstance(item, int) else 0
            yield Entry(name, not isinstance(item, int), item == "link", size, NOW - timedelta(days=size % 7))

    def close(self):
        self.closed = True


def deep(path, item):
    for part in reversed(path.split("\\")):
        item = {part: item}
    return item


def scan(tree, engine="auto", domains=(), **kwargs):
    share = FakeShare(tree)
    found = list(Scanner(share, ROOT, engine, domains, **kwargs).folders())
    return [p for top in found for p in top.profiles], [u for top in found for u in top.unreadable], share


def denied():
    return RemoteError("denied", "Access denied")


@pytest.mark.parametrize(
    ("folder", "engine", "user"),
    [
        (f"{SID}_jdoe", FSLOGIX, "jdoe"),
        (f"j_doe_{SID}", FSLOGIX, "j_doe"),
        ("jane.doe", CPM, "jane.doe"),
        ("jane.doe.CORP", CPM, "jane.doe"),
        ("jane.doe.OTHER", CPM, "jane.doe.OTHER"),
        (".CORP", CPM, ".CORP"),
        ("<script>", CPM, "<script>"),
    ],
)
def test_user_name(folder, engine, user):
    assert resolve_profile_user(folder, engine, ["corp"]) == user


@pytest.mark.parametrize("name", ["Profile_jdoe.vhdx", "Profile_jdoe.VHD"])
def test_one_container_is_one_record_and_other_files_are_not_counted(name):
    profiles, _, _ = scan({f"{SID}_jdoe": {name: 5 * MB, "notes.txt": 900}})
    assert [(p.user, p.engine, p.size, p.files) for p in profiles] == [("jdoe", FSLOGIX, 5 * MB, 1)]
    assert profiles[0].folder == f"{SID}_jdoe\\{name}"


def test_profile_and_office_containers_are_two_records_of_one_user():
    profiles, _, _ = scan({f"{SID}_jdoe": {"Profile_jdoe.vhdx": 5, "ODFC_jdoe.vhdx": 6}})
    assert {(p.user, p.engine) for p in profiles} == {("jdoe", FSLOGIX), ("jdoe", OFFICE)}


def test_a_container_directly_in_the_root():
    profiles, _, _ = scan({"Profile_jdoe.vhdx": 5, "readme.txt": 1})
    assert [(p.user, p.folder, p.size) for p in profiles] == [("jdoe", "Profile_jdoe.vhdx", 5)]


@pytest.mark.parametrize(
    "tree",
    [
        {"UPM_Profile": {"a.dat": 10}, "extra.vhdx": 32},
        deep("Win2022x64\\ProfileContainer\\Win2022", {"ProfileContainer.vhdx": 42}),
        deep("Win2022x64\\OneDrive", {"OneDrive.vhdx": 42}),
        deep("MirrorFolders\\AppData", {"a.dat": 42}),
    ],
)
def test_citrix_folders_are_one_citrix_profile_with_everything_in_it(tree):
    profiles, _, _ = scan({"jane.doe.CORP": tree}, domains=["CORP"])
    assert [(p.user, p.engine, p.size) for p in profiles] == [("jane.doe", CPM, 42)]


def test_citrix_containers_are_counted():
    tree = deep("Win\\ProfileContainer\\Win", {"ProfileContainer.vhdx": 30, "ProfileContainer_1.vhdx": 5})
    [profile], _, _ = scan({"jane": tree | {"UPM_Profile": {"a": 7}}})
    assert (profile.size, profile.containers, profile.container_bytes) == (42, 2, 35)


def test_no_evidence_is_unknown_unless_the_share_is_named_as_citrix():
    assert scan({"jane": {"a.dat": 1}})[0][0].engine == UNKNOWN
    assert scan({"jane": {"a.dat": 1}}, CPM)[0][0].engine == CPM
    # A real FSLogix file wins over the setting.
    assert scan({f"{SID}_j": {"Profile_j.vhdx": 1}}, CPM)[0][0].engine == FSLOGIX


def test_largest_known_folder_and_caches():
    edge = deep(r"AppData\Local\Microsoft\Edge\User Data\Default", {"Cache": {"x": 100}, "Bookmarks": 7})
    edge["AppData"]["Local"]["Temp"] = {"t": 50}
    edge["AppData"]["Roaming"] = deep(r"Microsoft\Teams", {"Cache": {"y": 20}, "z": 3})
    [profile], _, _ = scan({"jane": {"UPM_Profile": edge}})
    assert profile.largest == (r"AppData\Local\Microsoft\Edge\User Data", 107)
    assert profile.known[r"AppData\Local\Temp"] == 50
    assert profile.cache == 123  # Edge cache and all of Teams, not the bookmarks


def test_a_denied_folder_makes_the_profile_incomplete_and_the_rest_is_counted():
    tree = {"jane": {"UPM_Profile": {"a": 10, "Secret": denied(), "Other": {"b": 5}}}, "john": {"c": 1}}
    (jane, john), gone, _ = scan(tree)
    assert (jane.size, jane.complete) == (15, False)
    assert (john.size, john.complete) == (1, True)
    assert gone == [(ROOT + r"\jane\UPM_Profile\Secret", "Access denied")]


def test_an_unreadable_profile_has_no_size():
    [profile], gone, _ = scan({f"{SID}_jdoe": denied()})
    assert (profile.size, profile.files, profile.complete) == (None, None, False)
    assert len(gone) == 1


def test_a_listing_that_breaks_half_way_is_incomplete():
    [profile], _, _ = scan({"jane": {"a": 10, "!": RemoteError("protocol", "Bad name")}})
    assert (profile.size, profile.complete) == (10, False)


def test_an_unreadable_root_is_an_error():
    with pytest.raises(RemoteError, match="Access denied"):
        list(Scanner(FakeShare(denied()), ROOT).folders())


def test_links_are_not_followed():
    [profile], gone, share = scan(
        {"jane": {"UPM_Profile": {"a": 1}, "Application Data": "link"}, "all": "link", "~snapshot": "link"}
    )
    assert [path for path, _ in gone] == [ROOT + r"\all"]
    assert (profile.size, profile.links, profile.complete) == (1, 1, True)
    assert not [p for p in share.listed if "Application Data" in p or p.endswith("all")]


def test_a_tree_without_end_stops():
    class Endless(FakeShare):
        def scan(self, path, root=False):
            self.listed.append(path)
            yield Entry("again", True, False, 0, None)

    share = Endless({})
    [top] = Scanner(share, ROOT).folders()
    assert not top.profiles[0].complete and len(share.listed) < 100


def test_too_many_folders_stops(monkeypatch):
    monkeypatch.setattr("app.packs.profiles_scan.MAX_FOLDERS", 5)
    [profile], gone, share = scan({"jane": {f"d{n}": {"a": 1} for n in range(20)}})
    assert not profile.complete and len(share.listed) == 6 and "too many" in gone[0][1]


def test_windows_folders_are_skipped():
    assert scan({"$RECYCLE.BIN": denied(), "System Volume Information": denied()})[:2] == ([], [])


def test_domain_folders_hold_users():
    profiles, _, _ = scan(
        {"CORP": {"jane": {"UPM_Profile": {"a": 1}}, "john": {"UPM_Profile": {}}}}, domains=["corp"]
    )
    assert [(p.user, p.folder) for p in profiles] == [("jane", r"CORP\jane"), ("john", r"CORP\john")]


@pytest.mark.parametrize(("failures", "size"), [(1, 5), (2, None)])
def test_a_lost_connection_is_tried_once_more(failures, size):
    class Shaky(FakeShare):
        left = failures

        def scan(self, path, root=False):
            if path.endswith("jane") and self.left:
                self.left -= 1
                yield Entry("a", False, False, 5, NOW)
                raise RemoteError("unreachable", "Lost")
            yield from super().scan(path, root)

    scanner = Scanner(Shaky({"jane": {"a": 5}}), ROOT)
    if size is None:
        with pytest.raises(ShareLost):
            list(scanner.folders())
    else:
        assert [t.profiles[0].size for t in scanner.folders()] == [size]  # not counted twice


def test_breakdown_adds_up_and_names_the_deepest_folder_that_explains_the_size():
    tree = {
        "jane": {
            "UPM_Profile": deep(r"AppData\Local\Chrome", {"Cache": {"x": 95}, "b": 2}) | {"Docs": {"d": 9}}
        }
    }
    got = Scanner(FakeShare(tree), ROOT).breakdown("jane")
    assert (got["size_bytes"], got["file_count"], got["complete"]) == (106, 3, True)
    sizes = {f["folder"]: f["bytes"] for f in got["folders"]}
    assert sizes == {r"UPM_Profile\AppData\Local\Chrome\Cache": 95, r"UPM_Profile\Docs": 9}
    assert got["folders"][0]["bytes"] == 95


def test_breakdown_can_stop_early_and_says_so():
    calls = iter([False, True])
    got = Scanner(FakeShare({"jane": {"a": 3, "b": {"c": 1}}}), ROOT).breakdown(
        "jane", stop=lambda: next(calls)
    )
    assert got["size_bytes"] == 3 and not got["complete"] and "time" in got["unreadable"][0]["reason"]


def test_breakdown_of_an_unreadable_folder_is_an_error():
    with pytest.raises(RemoteError, match="denied"):
        Scanner(FakeShare({"jane": denied()}), ROOT).breakdown("jane")
