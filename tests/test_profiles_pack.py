"""Rules and collector of the profiles pack, with a made-up share, hosts and Monitor."""

import re
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest
from test_profiles_scan import MB, NOW, SID, FakeShare, deep

from app.db import Database, migrate
from app.models import Cancelled, RemoteError
from app.packs import profiles
from app.packs.profiles import CHECKS, GB, PACKS, collect, previous_sizes

KNOWN = {c.id: c for c in CHECKS}
ROOT = r"\\fs1\profiles"


def judge(check, value, **limits):
    return KNOWN[check].judge(value, KNOWN[check].thresholds | limits)


def test_every_check_is_there_once():
    assert [c.id for c in CHECKS] == [f"PRO-{n:02}" for n in range(1, 13)]
    assert all(c.kinds == {"onprem", "cloud"} and not c.needs_pvs and c.value_doc for c in CHECKS)
    assert PACKS[0].id == "profiles" and set(PACKS[0].checks) == set(KNOWN)


def host(**values):
    base = {
        "fslogix": "Not set",
        "office": "Not set",
        "cpm": "Not found in policy",
        "cpm_store": None,
        "cpm_container": None,
        "services": {"frxsvc": "Not installed", "ctxProfile": "Not installed"},
        "cpm_share": True,
    }
    return base | values


def estate(**values):
    base = {"fslogix": 0, "office": 0, "cpm": 0, "unknown": 0, "hosts": None, "complete": True}
    return base | {"source": "Storage-Only"} | values


@pytest.mark.parametrize(
    ("check", "value", "status", "text"),
    [
        ("PRO-01", "FSLogix", "info", "FSLogix"),
        ("PRO-01", "FSLogix ODFC", "info", "Office container"),
        ("PRO-01", "CPM", "info", "Citrix Profile Management"),
        ("PRO-01", "Both", "info", "FSLogix and Citrix"),
        ("PRO-01", "Unknown", "unknown", "Nothing in this folder"),
        ("PRO-01", {"profiles": 0}, "info", "No profiles found"),
        ("PRO-01", estate(fslogix=2), "info", "All FSLogix (Storage-Only)"),
        ("PRO-01", estate(cpm=2), "info", "All Citrix CPM"),
        ("PRO-01", estate(cpm=2, office=1), "info", "Mixed / Hybrid"),
        ("PRO-01", estate(cpm=2, hosts={"read": 1, "fslogix": 1, "cpm": 0}), "info", "Mixed / Hybrid"),
        ("PRO-01", estate(unknown=2), "unknown", "Undetected"),
        ("PRO-01", estate(cpm=2, complete=False), "info", "Not every share"),
        ("PRO-02", host(fslogix="On", cpm="On"), "warning", "both on"),
        ("PRO-02", host(cpm="On", cpm_share=False), "warning", "Add the share"),
        ("PRO-02", host(cpm="On", cpm_share=None), "unknown", "could not all be checked"),
        ("PRO-02", host(cpm="On", office="On"), "info", "Hybrid"),
        ("PRO-02", host(cpm="On"), "info", "Citrix Profile Management"),
        ("PRO-02", host(fslogix="On"), "info", "FSLogix profiles"),
        ("PRO-02", host(office="On", cpm="Off"), "info", "Office containers only"),
        ("PRO-02", host(services={"ctxProfile": "Running"}), "info", "not found in policy, although"),
        ("PRO-03", {"bytes": 15 * GB, "complete": True}, "ok", "15.0 GB"),
        ("PRO-03", {"bytes": 15 * GB + 1, "complete": True}, "warning", "over 15 GB"),
        ("PRO-03", {"bytes": 16 * GB, "complete": False}, "warning", "At least 16.0 GB"),
        ("PRO-03", {"bytes": 5, "complete": False}, "unknown", "Incomplete"),
        ("PRO-04", {"days": 0, "complete": True}, "ok", "today"),
        ("PRO-04", {"days": 89, "complete": False}, "ok", "89 days"),
        ("PRO-04", {"days": 90, "complete": True}, "info", "possibly stale. Do not delete"),
        ("PRO-04", {"days": 90, "complete": False}, "unknown", "could not be read"),
        ("PRO-05", {"folder": "Temp", "bytes": 2 * MB, "complete": True}, "info", "Temp: 2 MB"),
        ("PRO-05", {"folder": None, "bytes": 0, "complete": True}, "info", "No known"),
        ("PRO-05", {"folder": None, "bytes": 0, "complete": False}, "unknown", "Incomplete"),
        ("PRO-06", {"folder": "Temp", "bytes": 2 * MB}, "info", "Temp: 2 MB"),
        ("PRO-07", {"unreadable": 0, "read": 12}, "ok", "All folders were read (12)"),
        ("PRO-07", {"unreadable": 2, "read": 10}, "unknown", "Incomplete: 2 of 12"),
        ("PRO-08", {"matched": False, "days": 30}, "info", "No session in the last 30 days"),
        (
            "PRO-08",
            {"matched": True, "delivery_group": "DG", "last_session": "2026-12-01T08:09:10Z", "days": 30},
            "info",
            "DG, last session started 2026-12-01 08:09 UTC",
        ),
        ("PRO-09", {"bytes": 2 * GB - 1, "complete": True}, "ok", "caches"),
        ("PRO-09", {"bytes": 2 * GB, "complete": False}, "warning", "Exclude"),
        ("PRO-09", {"bytes": 1, "complete": False}, "unknown", "Incomplete"),
        (
            "PRO-10",
            {"bytes": 14 * GB, "previous_bytes": 10 * GB, "since": "2026-11-01"},
            "info",
            "+4.0 GB since 2026-11-01",
        ),
        ("PRO-10", {"bytes": 10 * GB, "previous_bytes": 14 * GB, "since": "2026-11-01"}, "info", "-4.0 GB"),
        ("PRO-11", {"count": 2, "bytes": 5}, "info", "2 Citrix container files"),
        ("PRO-12", {"fslogix": 1, "office": 0, "cpm": 1}, "warning", "FSLogix profile container and"),
        ("PRO-12", {"fslogix": 0, "office": 1, "cpm": 1}, "info", "Office container beside"),
        ("PRO-12", {"fslogix": 1, "office": 1, "cpm": 0}, "ok", "One profile engine"),
        ("PRO-12", {"users": 3, "both": 0}, "ok", "0 of 3"),
        ("PRO-12", {"users": 3, "both": 1}, "warning", "1 of 3"),
        ("PRO-12", {"users": 3, "both": 0, "complete": False}, "unknown", "Not every user could be checked"),
        ("PRO-12", {"users": 3, "both": 1, "complete": False}, "warning", "At least 1 of 3"),
    ],
)
def test_rules(check, value, status, text):
    verdict = judge(check, value)
    assert verdict.status == status, verdict
    assert text in verdict.text


def test_limits_of_the_site_are_used():
    assert judge("PRO-03", {"bytes": 3 * GB, "complete": True}, profile_size_warning_gb=2).status == "warning"
    assert judge("PRO-04", {"days": 9, "complete": True}, profile_stale_days=9).status == "info"
    assert judge("PRO-09", {"bytes": GB, "complete": True}, profile_cache_warning_gb=1).status == "warning"


# Collector -----------------------------------------------------------------
@pytest.fixture
def world(monkeypatch, fake_context):
    """run(shares={path: tree or error}, ...) -> sink"""
    monitor = {"answer": []}

    def make(shares=None, engine="auto", answers=None, **config):
        opened = shares or {}

        class Share:
            tried = []

            def __init__(self, credential):
                self.closed = threading.Event()

            def scan(self, path, root=False):
                name = next(r for r in opened if path.startswith(r))
                Share.tried.append(path)
                tree = opened[name]
                if isinstance(tree, Exception):
                    raise tree
                if hasattr(tree, "scan"):
                    yield from tree.scan(path, root)
                else:
                    yield from FakeShare(tree, name).scan(path, root)

            def close(self):
                self.closed.set()

        monkeypatch.setattr(profiles, "SmbShare", Share)

        def read(ctx):
            def get(query):
                monitor["query"] = query
                if isinstance(monitor["answer"], Exception):
                    raise monitor["answer"]
                return monitor["answer"]

            return get

        monkeypatch.setattr(profiles, "reader", read)
        paths = [{"path": p, "engine": engine} for p in (config.pop("paths", None) or opened)]
        ctx, sink = fake_context(answers, profile_shares=paths, **config)
        ctx.share = Share
        return ctx, sink

    make.monitor = monitor
    return make


def said(sink, check, entity=None):
    found = [o for o in sink.observations if o.check == check and entity in (None, o.entity)]
    assert entity is None or len(found) == 1, [
        (o.check, o.entity) for o in sink.observations if o.check == check
    ]
    return found if entity is None else found[0]


def status(sink, check, entity):
    one = said(sink, check, entity)
    return judge(check, one.value).status if one.read == "ok" else one.read


def no_repeats(sink):
    keys = [(o.check, o.entity) for o in sink.observations]
    assert len(keys) == len(set(keys))
    return {o.check for o in sink.observations}


HOST_KEYS = {
    "fslogix_enabled": None,
    "odfc_enabled": None,
    "odfc_policy_enabled": None,
    "cpm_active": None,
    "cpm_store": None,
    "cpm_container": None,
    "service:frxsvc": "Not installed",
    "service:ctxProfile": "Not installed",
}


def rows(**values):
    return [{"key": k, "value": values.get(k, v)} for k, v in HOST_KEYS.items()]


def test_a_normal_scan(world):
    fslogix = {f"{SID}_jdoe": {"Profile_jdoe.vhdx": 5, "ODFC_jdoe.vhdx": 6}}
    citrix = {
        "jdoe": {"UPM_Profile": {"a": 3}},
        "jane": {"UPM_Profile": deep(r"AppData\Local\Temp", {"t": 9})},
    }
    world.monitor["answer"] = [
        {
            "StartDate": "2026-12-20T08:00:00Z",
            "User": {"UserName": "JDoe"},
            "Machine": {"DesktopGroup": {"Name": "Desktops"}},
        },
        {"StartDate": "2026-12-01T08:00:00Z", "User": {"UserName": "jdoe"}, "Machine": None},
        {"StartDate": None, "User": None, "Machine": None},
    ]
    ctx, sink = world(
        {r"\\fs1\fslogix": fslogix, r"\\fs1\upm": citrix},
        answers={"profile_host": rows(cpm_active=1)},
        sampled_hosts=["vda1"],
    )
    collect(ctx)
    assert no_repeats(sink) == set(KNOWN)
    upm = r"jane|\\fs1\upm\jane"
    assert said(sink, "PRO-05", upm).value["folder"] == r"AppData\Local\Temp"
    assert said(sink, "PRO-03", upm).value == {"bytes": 9, "complete": True}
    assert said(sink, "PRO-03", "jdoe|All profiles").value["bytes"] == 14
    assert status(sink, "PRO-12", "jdoe") == "warning"
    assert said(sink, "PRO-12", "All profiles").value == {"users": 2, "both": 1, "complete": True}
    assert said(sink, "PRO-08", "jdoe").value["delivery_group"] == "Desktops"
    assert said(sink, "PRO-08", "jane").value["matched"] is False
    assert said(sink, "PRO-02", "vda1").value["cpm_share"] is True
    whole = said(sink, "PRO-01", "Whole site").value
    assert (whole["fslogix"], whole["office"], whole["cpm"], whole["source"]) == (1, 1, 2, "Storage+Host")
    # A session that began long ago and is still open, or ended lately, counts as a session in the period.
    assert re.search(
        r"^Sessions\?\$filter=EndDate ge \d{4}-\d\d-\d\dT[\d:]+Z or EndDate eq null&", world.monitor["query"]
    )
    assert len(sink.records["profile"]) == 4


def test_records_fit_the_table_and_growth_uses_the_last_complete_reading(world, database_url):
    migrate(database_url, None, None)
    ctx, sink = world({ROOT: {"jane": {"UPM_Profile": {"a": 14}}}})
    collect(ctx)
    [row] = sink.records["profile"]
    database = Database(database_url)
    with database.connection() as conn:
        site = conn.execute(
            "INSERT INTO sites (name, kind, config) VALUES ('a', 'onprem', '{}') RETURNING id"
        ).fetchone()["id"]

        def add(size, days, flags):
            run = conn.execute(
                "INSERT INTO runs (id, site_id, site_name, site_kind, packs, trigger, status) VALUES"
                " (gen_random_uuid(), %s, 'a', 'onprem', '{profiles}', 'manual', 'done') RETURNING id",
                (site,),
            ).fetchone()["id"]
            values = row | {"run_id": run, "site_id": site, "size_bytes": size, "flags": flags}
            values["scanned_at"] = NOW - timedelta(days=days)
            names = ", ".join(values)
            marks = ", ".join(f"%({n})s" for n in values)
            conn.execute(f"INSERT INTO profiles ({names}) VALUES ({marks})", values)

        add(10, 9, [])
        add(11, 5, ["Incomplete"])
        add(None, 3, ["Incomplete"])
        add(99, -1, [])
        found = previous_sizes(conn, site, NOW)
    database.close()
    assert found == {(ROOT, "jane"): (10, NOW - timedelta(days=9))}
    ctx, sink = world({ROOT: {"jane": {"UPM_Profile": {"a": 14}}}})
    ctx.previous_profiles = found
    collect(ctx)
    value = said(sink, "PRO-10", rf"jane|{ROOT}\jane").value
    assert (value["bytes"], value["previous_bytes"]) == (14, 10)


def test_an_empty_share_is_not_an_error(world):
    ctx, sink = world({ROOT: {}})
    collect(ctx)
    no_repeats(sink)
    assert judge("PRO-01", said(sink, "PRO-01", ROOT).value).text == "No profiles found"
    assert said(sink, "PRO-03", ROOT).read == "not_applicable"
    assert said(sink, "PRO-07", ROOT).value["unreadable"] == 0


def test_no_shares_and_no_hosts_is_not_applicable(world):
    ctx, sink = world()
    collect(ctx)
    assert no_repeats(sink) == set(KNOWN)
    assert {o.read for o in sink.observations} == {"not_applicable"}


def test_hosts_alone_still_give_an_answer(world):
    answers = {("vda1", "profile_host"): rows(fslogix_enabled=1), ("vda2", "profile_host"): None}
    ctx, sink = world(answers=answers, sampled_hosts=["vda1", "vda2"])
    collect(ctx)
    assert said(sink, "PRO-02", "vda2").read == "failed"
    whole = said(sink, "PRO-01", "Whole site").value
    assert (whole["source"], whole["hosts"]["fslogix"], whole["complete"]) == ("Host-Only", 1, False)


def test_a_registry_value_that_fails_is_not_taken_as_off(world):
    answer = rows()
    answer[3] = {"key": "cpm_active", "error": "Access denied"}
    ctx, sink = world(answers={"profile_host": answer}, sampled_hosts=["vda1"])
    collect(ctx)
    found = said(sink, "PRO-02", "vda1")
    assert found.read == "failed" and "Access denied" in found.reason


def test_the_office_container_policy_counts_and_cpm_without_a_share_warns(world):
    answer = rows(odfc_policy_enabled=1, odfc_enabled=0, cpm_active=1)
    ctx, sink = world({ROOT: {}}, answers={"profile_host": answer}, sampled_hosts=["vda1"])
    collect(ctx)
    assert said(sink, "PRO-02", "vda1").value["office"] == "On"
    assert status(sink, "PRO-02", "vda1") == "warning"


def test_a_share_that_is_gone_fails_every_check_and_the_next_one_is_read(world):
    gone = RemoteError("unreachable", "The file server could not be reached")
    ctx, sink = world({r"\\bad\p": gone, ROOT: {"jane": {"UPM_Profile": {"a": 1}}}})
    collect(ctx)
    no_repeats(sink)
    for check in profiles.FROM_SHARES:
        assert said(sink, check, r"\\bad\p").read == "failed"
    assert said(sink, "PRO-03", rf"jane|{ROOT}\jane").read == "ok"
    assert said(sink, "PRO-01", "Whole site").value["complete"] is False


def test_a_refused_account_is_not_tried_on_the_next_share(world):
    ctx, sink = world({r"\\one\p": RemoteError("auth", "Refused"), r"\\two\p": {"jane": {}}})
    collect(ctx)
    assert "Not tried" in said(sink, "PRO-07", r"\\two\p").reason
    assert not [p for p in ctx.share.tried if "two" in p]


def test_a_denied_folder_is_unknown_and_its_neighbours_are_counted(world):
    tree = {
        "jane": {"UPM_Profile": {"a": 5, "Secret": RemoteError("denied", "Access denied")}},
        "bob": RemoteError("denied", "Access denied"),
    }
    ctx, sink = world({ROOT: tree})
    collect(ctx)
    no_repeats(sink)
    jane, bob = rf"jane|{ROOT}\jane", rf"bob|{ROOT}\bob"
    assert status(sink, "PRO-03", jane) == "unknown" and said(sink, "PRO-03", jane).value["bytes"] == 5
    assert said(sink, "PRO-03", bob).read == said(sink, "PRO-01", bob).read == "failed"
    assert said(sink, "PRO-07", rf"{ROOT}\jane\UPM_Profile\Secret").read == "failed"
    assert said(sink, "PRO-07", ROOT).value["unreadable"] == 2
    sizes = {r["folder"]: (r["size_bytes"], r["flags"]) for r in sink.records["profile"]}
    assert sizes == {"jane": (5, ["Incomplete"]), "bob": (None, ["Incomplete"])}


def test_monitor_that_does_not_answer_is_unavailable(world):
    world.monitor["answer"] = RemoteError("unreachable", "No answer")
    ctx, sink = world({ROOT: {"jane": {"UPM_Profile": {"a": 1}}}})
    collect(ctx)
    found = said(sink, "PRO-08", "All profiles")
    assert found.read == "failed" and "Unavailable" in found.reason


def test_the_same_share_twice_counts_once(world):
    ctx, sink = world({ROOT: {"jane": {"UPM_Profile": {"a": 1}}}}, paths=[ROOT, ROOT + "\\"])
    collect(ctx)
    no_repeats(sink)
    assert len(sink.records["profile"]) == 1


class Waits:
    """Lists one user, then a second one whose folder never answers."""

    def __init__(self, ctx_share):
        self.share = ctx_share

    def scan(self, path, root=False):
        if path.endswith("bob"):
            self.share.stuck.set()
            assert self.share.wake.wait(10)
            raise RemoteError("unreachable", "Closed")
        yield from FakeShare({"ann": {"UPM_Profile": {"a": 1}}, "bob": {}}, ROOT).scan(path, root)


class Holder:
    def __init__(self):
        self.stuck, self.wake = threading.Event(), threading.Event()


def stuck_scan(world, monkeypatch):
    held = Holder()
    ctx, sink = world({ROOT: Waits(held)})
    monkeypatch.setattr(ctx.share, "close", lambda self: held.wake.set())
    return ctx, sink, held


def test_cancelling_ends_a_waiting_read_and_keeps_finished_users(world, monkeypatch):
    ctx, sink, held = stuck_scan(world, monkeypatch)
    errors = []

    def run():
        try:
            collect(ctx)
        except Cancelled as err:
            errors.append(err)

    thread = threading.Thread(target=run)
    started = time.monotonic()
    thread.start()
    assert held.stuck.wait(5)
    ctx._cancel.set()
    thread.join(8)
    assert not thread.is_alive() and errors and time.monotonic() - started < 8
    assert [r["folder"] for r in sink.records["profile"]] == ["ann"]


def test_a_share_that_goes_silent_is_given_up(world, monkeypatch):
    ctx, sink, _ = stuck_scan(world, monkeypatch)
    monkeypatch.setattr(profiles, "IDLE_SECONDS", 0.2)
    collect(ctx)
    assert "30 minutes" in said(sink, "PRO-07", ROOT).reason
    assert [r["folder"] for r in sink.records["profile"]] == ["ann"]


def test_progress_is_told(world, monkeypatch):
    monkeypatch.setattr(profiles, "PROGRESS_SECONDS", 0)
    ctx, sink = world({ROOT: {"jane": {"UPM_Profile": {"a": 1}}}})
    collect(ctx)
    assert any("folders and" in m for m in sink.messages)


def test_days_since_last_write(world):
    old = datetime.now(UTC) - timedelta(days=100)

    class Old(FakeShare):
        def scan(self, path, root=False):
            for entry in super().scan(path, root):
                yield type(entry)(
                    entry.name, entry.is_dir, entry.is_link, entry.size, None if entry.name == "x" else old
                )

    ctx, sink = world(
        {ROOT: Old({"ann": {"UPM_Profile": {"a": 1}}, "bob": {"UPM_Profile": {"x": 1}}, "cy": {}}, ROOT)}
    )
    collect(ctx)
    assert said(sink, "PRO-04", rf"ann|{ROOT}\ann").value["days"] == 100
    assert said(sink, "PRO-04", rf"bob|{ROOT}\bob").read == "failed"
    assert said(sink, "PRO-04", rf"cy|{ROOT}\cy").read == "not_applicable"


# What was not read is never a clean result -----------------------------------
VHDX = {f"{SID}_jdoe": {"Profile_jdoe.vhdx": 5}}
CITRIX = {"UPM_Profile": {"a": 3}}
FSX, UPM = r"\\fs1\fslogix", r"\\fs1\upm"
DENIED = RemoteError("denied", "Access denied")


@pytest.mark.parametrize(
    "citrix",
    [
        RemoteError("unreachable", "The file server could not be reached"),  # a whole share
        {"jdoe": DENIED},  # the user's own folder
        {"jane": CITRIX, "jdoe": "link"},
        {"jane": CITRIX, "!": DENIED},  # the listing of the share broke off
        {"jane": CITRIX, "CORP": DENIED},  # a folder of a whole domain
    ],
)
def test_unread_places_leave_the_duplicate_check_open(world, citrix):
    ctx, sink = world({FSX: VHDX | {f"{SID}9_ann": {"Profile_ann.vhdx": 1, "ODFC_ann.vhdx": 1}}, UPM: citrix})
    ctx.site.config["known_domains"] = ["CORP"]
    collect(ctx)
    no_repeats(sink)
    assert status(sink, "PRO-12", "All profiles") == "unknown"
    assert said(sink, "PRO-01", "Whole site").value["complete"] is False
    if not isinstance(citrix, dict) or citrix.get("jdoe") is not DENIED:
        assert said(sink, "PRO-12", "ann").read == "failed"
    else:
        assert said(sink, "PRO-12", "jdoe").read == "failed"


def test_an_unread_folder_only_leaves_its_own_user_open(world):
    ann = {f"{SID}9_ann": {"Profile_ann.vhdx": 1, "ODFC_ann.vhdx": 1}}
    ctx, sink = world({FSX: ann, UPM: {"bob": DENIED}})
    collect(ctx)
    assert status(sink, "PRO-12", "ann") == "ok"
    assert status(sink, "PRO-12", "All profiles") == "unknown"
    # The unread folder may be Ann's, with a domain after her name.
    ctx, sink = world({FSX: ann, UPM: {"ann.CORP": DENIED}})
    collect(ctx)
    assert status(sink, "PRO-12", "ann") == "failed"


def test_an_unread_folder_beside_an_office_container_may_hold_a_profile(world):
    office = {f"{SID}_jdoe": {"ODFC_jdoe.vhdx": 5, "Profile": DENIED}}
    ctx, sink = world({FSX: office, UPM: {"jdoe": CITRIX}})
    collect(ctx)
    assert status(sink, "PRO-12", "jdoe") == "failed"
    assert status(sink, "PRO-12", "All profiles") == "unknown"


def test_the_domain_advice_names_the_other_folder(world):
    fslogix = {f"{SID}_jdoe": {"Profile_jdoe.vhdx": 5}}
    ctx, sink = world({FSX: fslogix, UPM: {"jdoe.CORP": CITRIX}})
    collect(ctx)
    assert "same person as jdoe.CORP. If CORP is" in said(sink, "PRO-12", "jdoe").reason
    assert "same person as jdoe. If CORP is" in said(sink, "PRO-12", "jdoe.CORP").reason


def test_a_duplicate_that_was_seen_stays_a_warning(world):
    ctx, sink = world({FSX: VHDX, UPM: {"jdoe": CITRIX, "bob": DENIED}})
    collect(ctx)
    assert status(sink, "PRO-12", "jdoe") == status(sink, "PRO-12", "All profiles") == "warning"


def test_a_linked_user_folder_is_told_and_not_counted_as_read(world):
    shares = {UPM: {"jane": CITRIX, "bob": "link"}}
    ctx, sink = world(shares)
    collect(ctx)
    found = said(sink, "PRO-07", rf"{UPM}\bob")
    assert found.read == "failed" and "link" in found.reason and "own profile share" in found.reason
    assert status(sink, "PRO-07", UPM) == "unknown"
    # Entered as its own share, as the message says, it is read there and no longer missed here.
    ctx, sink = world({rf"{UPM}\bob": CITRIX} | shares)
    collect(ctx)
    assert status(sink, "PRO-07", UPM) == "ok"
    assert not [o for o in sink.observations if o.read == "failed" and "link" in o.reason]


def test_a_share_with_only_links_was_not_read(world):
    ctx, sink = world(
        {UPM: {"jane": "link"}}, answers={"profile_host": rows(cpm_active=1)}, sampled_hosts=["v1"]
    )
    collect(ctx)
    no_repeats(sink)
    for check in profiles.FROM_SHARES:
        assert status(sink, check, UPM) in ("failed", "unknown")
    assert said(sink, "PRO-08", "All profiles").read == "failed"
    assert status(sink, "PRO-02", "v1") == "unknown"


def session(user):
    return {"StartDate": "2026-12-20T08:00:00Z", "User": {"UserName": user}, "Machine": None}


def test_a_folder_name_that_may_end_in_a_domain(world):
    shares = {FSX: VHDX, UPM: {"jdoe.CORP": CITRIX, "jane.doe": CITRIX}}
    world.monitor["answer"] = [session("jdoe")]
    ctx, sink = world(shares)
    collect(ctx)
    no_repeats(sink)
    for check in ("PRO-08", "PRO-12"):
        found = said(sink, check, "jdoe.CORP")
        assert found.read == "failed" and "Known Windows domains" in found.reason
    assert status(sink, "PRO-12", "All profiles") == "unknown"
    # A dot alone proves nothing.
    assert said(sink, "PRO-08", "jane.doe").value["matched"] is False
    assert not [o for o in said(sink, "PRO-12") if o.entity == "jane.doe"]
    ctx, sink = world(shares, known_domains=["corp"])
    collect(ctx)
    assert status(sink, "PRO-12", "jdoe") == status(sink, "PRO-12", "All profiles") == "warning"
    assert said(sink, "PRO-08", "jdoe").value["matched"] is True


def test_dotted_names_of_different_people_are_fine(world):
    ctx, sink = world({FSX: VHDX, UPM: {"jane.doe": CITRIX, "bob": CITRIX}})
    collect(ctx)
    assert status(sink, "PRO-12", "All profiles") == "ok"
