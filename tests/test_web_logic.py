"""What the pages say about results: comparison, places, sessions, times and errors. Needs Node.js."""

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

JS = Path(__file__).resolve().parent.parent / "web" / "js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js is not installed")

BAD = ("error", "warning")
FINE = ("ok", "info")
STATUSES = (*BAD, *FINE, "unknown", "not_applicable")


def js(module: str, code: str, given: Any = None, zone: str = "America/New_York") -> Any:
    """Run code with everything a page module exports as m and the given data as d."""
    script = f"""
      const m = await import({json.dumps((JS / module).as_uri())});
      const d = {json.dumps(given)};
      const answer = await (async () => {{ {code} }})();
      console.log(JSON.stringify(answer ?? null));
    """
    assert NODE
    done = subprocess.run(
        [NODE, "--input-type=module", "--no-warnings", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={"TZ": zone},
        timeout=30,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def row(status: str, check: str = "X-01", entity: str = "SRV", **more: Any) -> dict[str, Any]:
    return {
        "pack": "site",
        "check_id": check,
        "title": "Check",
        "entity": entity,
        "status": status,
        "text": "T",
    } | more


def run(*rows: dict[str, Any], packs: tuple[str, ...] = ("site",)) -> dict[str, Any]:
    return {"packs": list(packs), "results": list(rows)}


GROUPS = """
  const found = m.compare(d.now, d.before);
  return Object.fromEntries(m.CHANGES.map(([key]) => [key, found[key].length]).concat([["other", found.other]]));
"""


def groups(now: dict[str, Any], before: dict[str, Any]) -> set[str]:
    found = js("findings.js", GROUPS, {"now": now, "before": before})
    return {name for name, count in found.items() if count}


def wanted(was: str | None, now: str | None) -> set[str]:
    """The one group a change belongs to. None is a result that is not in the run."""
    if was == now:
        return set()
    if now in BAD:
        return {"eased"} if (was, now) == ("error", "warning") else {"fresh"}
    if now == "unknown":
        return {"lost"} if was in BAD else {"unread"}
    if was in BAD:
        return {"solved"} if now in FINE else {"gone"}
    if was == "unknown" and now in FINE:
        return {"read"}
    return {"other"}


def test_every_change_of_status_lands_in_one_group() -> None:
    choices = (None, *STATUSES)
    pairs = [(was, now) for was in choices for now in choices if was or now]
    # One script for all pairs, as starting Node takes longer than the comparison
    data = [
        {"before": run(*[row(was)] if was else []), "now": run(*[row(now)] if now else [])}
        for was, now in pairs
    ]
    code = f"const one = (d) => {{ {GROUPS} }}; return d.map(one);"
    found = [{name for name, count in one.items() if count} for one in js("findings.js", code, data)]
    assert dict(zip(pairs, found, strict=True)) == {pair: wanted(*pair) for pair in pairs}


def test_problems_of_a_pack_that_was_not_run_before_are_not_called_new() -> None:
    now = run(row("error"), row("ok", "N-01", pack="network"), row("error", "N-02", pack="network"))
    now["packs"] = ["site", "network"]
    assert groups(now, run(row("error"))) == {"unasked"}


def test_what_is_not_known_in_a_pack_that_was_not_run_before_is_shown() -> None:
    now = run(row("ok"), row("unknown", "N-01", pack="network"), packs=("site", "network"))
    assert groups(now, run(row("ok"))) == {"unasked"}


def test_a_pack_that_is_not_in_this_run_is_not_called_gone() -> None:
    before = run(row("error"), row("error", "N-01", pack="network"), packs=("site", "network"))
    assert groups(run(row("error")), before) == set()


def test_times_in_a_place_are_shown_in_the_zone_of_the_site() -> None:
    entity = "SRV|2026-12-23T21:48:00+00:00|jsmith"
    assert (
        js("format.js", "return m.place(d, 'Europe/Amsterdam')", entity)
        == "SRV, 23 Dec 2026, 22:48 (Europe/Amsterdam), jsmith"
    )
    assert js("format.js", "return m.place(d)", entity) == "SRV, 23 Dec 2026, 16:48, jsmith"


def test_a_zone_is_named_only_when_it_is_not_the_one_of_the_browser() -> None:
    code = "return d.map((zone) => m.zoneNote(zone))"
    zones = ["Europe/Amsterdam", "America/New_York", "US/Eastern", "", None, "Not/AZone"]
    assert js("format.js", code, zones) == [" (Europe/Amsterdam)", "", "", "", "", ""]


SESSION = [
    row(
        "warning",
        "STK-03",
        "9101",
        pack="stuck",
        title="Not active for too long",
        text="DOM\\u1: Disconnected",
    ),
    row("info", "STK-07", "9101", pack="stuck", value="HOST1", text="HOST1"),
    row(
        "info",
        "STK-10",
        "9101",
        pack="stuck",
        value={"user": "DOM\\u1", "brokering_user": "DOM\\u1"},
        text="DOM\\u1",
    ),
    row("error", "STK-13", "9101", pack="stuck", title="Last state change", text="11.3 hours ago"),
    row("info", "STK-07", "9102", pack="stuck", value="", text="None"),
    row(
        "warning",
        "STK-10",
        "9102",
        pack="stuck",
        title="User",
        value={"user": "", "brokering_user": "DOM\\u2"},
        text="DOM\\u2 (x)",
    ),
    row("error", "STK-14", "9102", pack="stuck", title="Sign-in in progress", text="Yes"),
    row("ok", "STK-04", "All sessions", pack="stuck"),
    row("ok", "ICA-01", "9200", pack="protocol"),
    row("ok", "X-01", "9101", pack="site"),
]


def test_a_session_number_is_shown_with_its_user_and_machine() -> None:
    code = "const names = m.sessionNames(d); return d.map((item) => m.where(item, names))"
    found = js("findings.js", code, SESSION)
    first, second = "session 9101 of DOM\\u1 on HOST1", "session 9102 of DOM\\u2"
    assert found == [first] * 4 + [second] * 3 + ["All sessions", "session 9200", "9101"]


def test_a_server_or_person_keeps_its_own_first_letter() -> None:
    code = "const names = m.sessionNames(d); return d.map((item) => m.whereTitle(item, names))"
    given = [row("ok", entity="srv01.example"), row("ok", entity="jane.doe"), SESSION[8]]
    assert js("findings.js", code, given) == ["srv01.example", "jane.doe", "Session 9200"]


def test_a_live_result_without_a_value_still_names_the_session() -> None:
    live = [{k: v for k, v in one.items() if k != "value"} for one in SESSION]
    code = "const names = m.sessionNames(d); return m.where(d[0], names)"
    assert js("findings.js", code, live) == "session 9101 of DOM\\u1 on HOST1"


def lines(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    problems = "d.filter((one) => ['error', 'warning', 'unknown'].includes(one.status))"
    return js("findings.js", f"return m.problemLines({problems}, m.sessionNames(d))", rows)


def test_one_stuck_session_is_one_line_that_says_what_is_wrong() -> None:
    found = {line["title"]: line for line in lines(SESSION)}
    assert set(found) == {"Session 9101 of DOM\\u1 on HOST1", "Session 9102 of DOM\\u2"}
    line = found["Session 9101 of DOM\\u1 on HOST1"]
    assert (line["status"], line["count"], line["search"]) == ("error", 1, "9101")
    assert line["text"] == "Last state change: 11.3 hours ago. Not active for too long: Disconnected"
    assert found["Session 9102 of DOM\\u2"]["text"].startswith("Sign-in in progress: Yes. User: ")


def test_many_sessions_share_one_line_for_each_status() -> None:
    many = [
        row("error", "STK-14", str(n), pack="stuck", title="Sign-in in progress", text="Yes")
        for n in range(7)
    ]
    many.append(row("unknown", "ICA-01", "99", pack="protocol", title="Session number", text="No answer"))
    found = lines(many)
    assert [(line["title"], line["count"]) for line in found] == [
        ("7 sessions with errors", 7),
        ("1 session not fully known", 1),
    ]
    assert found[0]["text"] == "Such as session 0. Sign-in in progress: Yes"


def test_a_check_with_several_places_stays_one_line() -> None:
    found = lines(
        [row("warning", entity="A"), row("warning", entity="B"), row("error", "X-02", "C", text="Down")]
    )
    assert [(line["title"], line["text"]) for line in found] == [
        ("Check", "2 places, such as A: T"),
        ("Check on C", "Down"),
    ]


def test_the_badge_of_slow_sessions_names_the_cause() -> None:
    code = "return d.map((cause) => m.findingLabel({ status: 'problem', cause }, 'network')[1])"
    found = js("findings.js", code, ["host", "network", "mixed", "unknown", None])
    assert found == ["Slow: session hosts", "Slow: network", "Slow: both", "Slow", "Slow"]
    # The cause of another finding is a phase or a disk, never one of these
    assert js("findings.js", "return m.findingLabel({ status: 'problem', cause: 'disk' }, 'hosts')") == [
        "warning",
        "Slow",
    ]
    assert js("findings.js", "return m.findingLabel({ status: 'ok', cause: null }, 'network')") == [
        "ok",
        "Not slow",
    ]
    assert js("findings.js", "return m.findingLabel(undefined, 'network')")[0] == "unknown"


def test_a_message_of_the_server_goes_to_the_field_it_names() -> None:
    labels = ["Mail server", "Port", "Recipients", "Sender"]
    messages = {
        "Recipients: enter one address per line": ["Recipients", "Enter one address per line"],
        "recipients: a: b": ["Recipients", "A: b"],
        "Recipients: jan is not a plain e-mail address": ["Recipients", "jan is not a plain e-mail address"],
        "Sender: that is not known": ["Sender", "That is not known"],
        "The database is not available. Try again in a minute.": None,
        "Something else: wrong": None,
        "Port:": None,
    }
    messages["Recipients: ops team at example is not a plain e-mail address"] = [
        "Recipients",
        "ops team at example is not a plain e-mail address",
    ]
    code = "return d.messages.map((text) => m.namedField(text, d.labels))"
    assert js("findings.js", code, {"messages": list(messages), "labels": labels}) == list(messages.values())


def test_dates_must_both_be_there_and_in_order() -> None:
    code = "return d.map(([from, to]) => m.dateErrors(from, to).map(Boolean))"
    days = [
        ["", ""],
        ["2026-01-02", ""],
        ["", "2026-01-02"],
        ["2026-01-02", "2026-01-01"],
        ["2026-01-01", "2026-01-01"],
        ["x", "2026-13-01"],
    ]
    assert js("findings.js", code, days) == [
        [True, True],
        [False, True],
        [True, False],
        [False, True],
        [False, False],
        [True, True],
    ]


def test_help_says_what_the_app_does() -> None:
    about = js(
        "config.js", "return Object.fromEntries(Object.entries(m.SETTINGS).map(([k, v]) => [k, v.help]))"
    )
    assert "user.DOMAIN" in about["known_domains"]
    assert "in turn" in about["controllers"]
    assert "in turn" in about["monitor_url"]
    assert "first one you enter" not in about["monitor_url"]


def log_rows(*numbers: int) -> list[dict[str, Any]]:
    """Entries of the log, one second apart, with the number as id."""
    return [{"id": n, "at": f"2026-12-24T10:{n // 60:02}:{n % 60:02}.000Z"} for n in numbers]


def merged(rows: list[int], page: list[int], total: int, since: str = "") -> list[int] | None:
    code = "return m.mergeNewest(d.rows, d.found, d.since)?.map((row) => row.id) ?? null"
    found = {"rows": log_rows(*page), "total": total}
    return js("logs.js", code, {"rows": log_rows(*rows), "found": found, "since": since})


def test_log_filters_survive_the_address() -> None:
    own = {"level": "warning", "area": "winrm", "site": "3", "time": "own", "from": "2026-12-01T10:00"}
    own |= {"run": "0f8fad5b-d9cb-469f-a165-70867728950e", "q": "a b", "sort": "duration", "dir": "asc"}
    code = """
      const clean = (all) => Object.fromEntries(Object.entries(all).filter(([, value]) => value !== ""));
      return d.map((params) => clean(m.toParams(m.readFilters(params))));
    """
    given = [{}, own, {"time": "1h", "follow": "1"}, {"sort": "at", "dir": "asc"}]
    assert js("logs.js", code, given) == given


def test_log_filters_that_are_wrong_become_the_usual_ones() -> None:
    wrong = {"level": "loud", "area": "constructor", "site": "x", "time": "toString", "run": "<b>"}
    wrong |= {"sort": "id; DROP", "dir": "up", "from": "2026-12-01T10:00"}
    code = (
        "return [m.readFilters(d), m.readFilters({}), m.readFilters({time: 'own', from: '2026-99-99T10:00'})]"
    )
    found, usual, own = js("logs.js", code, wrong)
    assert found == usual
    assert (usual["level"], usual["sort"], usual["dir"], usual["follow"]) == ("debug", "at", "desc", False)
    assert own["from"] == ""


def test_the_log_is_followed_only_with_the_newest_on_top() -> None:
    code = "return d.map((params) => m.readFilters({ ...params, follow: '1' }).follow)"
    assert js("logs.js", code, [{}, {"dir": "asc"}, {"sort": "level"}]) == [True, False, False]


def test_log_times_go_to_the_server_in_utc() -> None:
    code = "return d.map((params) => m.toQuery(m.readFilters(params), Date.parse('2026-12-24T12:00:00Z')))"
    times = {"time": "own", "from": "2026-12-01T10:00", "to": "2026-12-01T10:05"}
    everything, quarter, own = js("logs.js", code, [{}, {"time": "15m"}, times])
    assert (everything["since"], everything["until"]) == ("", "")
    assert (quarter["since"], quarter["until"]) == ("2026-12-24T11:45:00.000Z", "")
    # The last minute counts in full
    assert (own["since"], own["until"]) == ("2026-12-01T15:00:00.000Z", "2026-12-01T15:05:59.999Z")


def test_log_times_must_be_in_order() -> None:
    code = "return d.map(([from, to]) => Boolean(m.timesError({ time: 'own', from, to })))"
    late, early = "2026-12-02T10:00", "2026-12-01T10:00"
    assert js("logs.js", code, [[late, early], [early, late], [late, ""], [early, early]]) == [
        True,
        False,
        False,
        False,
    ]


def test_a_second_click_on_a_log_heading_turns_the_order() -> None:
    code = "return d.map(([sort, dir, key]) => Object.values(m.nextSort({ sort, dir }, key)))"
    clicks = [["at", "desc", "at"], ["at", "desc", "level"], ["at", "desc", "area"], ["area", "asc", "area"]]
    assert js("logs.js", code, clicks) == [
        ["at", "asc"],
        ["level", "desc"],
        ["area", "asc"],
        ["area", "desc"],
    ]


def test_log_areas_are_named_in_the_order_the_server_sorts_them() -> None:
    names = js("logs.js", "return Object.entries(m.AREAS)")
    assert [area for area, _ in names] == sorted(area for area, _ in names)
    assert [name for _, name in names] == sorted((name for _, name in names), key=str.lower)


def test_a_log_level_counts_the_worse_ones_too() -> None:
    counts = {"debug": 1000, "info": 20, "warning": 3, "error": 1}
    found = [label for _, label in js("logs.js", "return m.levelChoices(d)", counts)]
    assert [label.split("(")[1] for label in found] == ["1024)", "24)", "4)", "1)"]


def test_new_log_entries_go_on_top_once() -> None:
    assert merged([5, 4, 3], [7, 6, 5], 5) == [7, 6, 5, 4, 3]
    assert merged([5, 4, 3], [5, 4, 3], 3) == [5, 4, 3]
    # Written a little late: it goes where its time belongs
    assert merged([5, 3], [6, 5, 4], 4) == [6, 5, 4, 3]
    assert merged([], [2, 1], 9) == [2, 1]


def test_a_gap_or_a_cleared_log_is_not_hidden() -> None:
    assert merged([3, 2, 1], [9, 8], 9) is None
    assert merged([5, 4, 3], [6, 5], 3) is None
    assert merged([5, 4, 3], [6], 1) == [6]


def test_log_entries_that_are_too_old_by_now_go_away() -> None:
    assert merged([5, 4, 3], [6, 5], 3, "2026-12-24T10:00:04.000Z") == [6, 5, 4]


def test_a_followed_log_does_not_grow_for_ever() -> None:
    code = "return m.mergeNewest(d.rows, d.found).length === m.KEEP"
    found = {"rows": log_rows(2001, 2000), "total": 2001}
    assert js("logs.js", code, {"rows": log_rows(*range(2000, 0, -1)), "found": found})


def test_an_entry_that_moved_to_the_next_page_is_shown_once() -> None:
    code = "return m.appendRows(d.rows, d.page).map((row) => row.id)"
    assert js("logs.js", code, {"rows": log_rows(5, 4), "page": log_rows(4, 3)}) == [5, 4, 3]


def test_log_details_are_readable() -> None:
    values = [None, "", 0, False, ["a", "b"], [], {"not_known": 2, "ok": True}, [{"a": 1}]]
    assert js("logs.js", "return d.map(m.detailText)", values) == [
        "None",
        "None",
        "0",
        "No",
        "a, b",
        "None",
        "not known: 2, ok: Yes",
        '{"a":1}',
    ]
    assert js("logs.js", "return [m.brief('abcdef', 3), m.brief('abc', 3)]") == ["abc…", "abc"]


def test_log_times_have_milliseconds() -> None:
    assert js("format.js", "return m.preciseClock(d)", "2026-12-24T15:04:05.067Z") == "10:04:05.067"
