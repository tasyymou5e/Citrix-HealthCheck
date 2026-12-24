"""The account under "Working as": its name, how long it is kept, and what makes the page forget it."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from test_web_logic import JS, js, pytestmark  # noqa: F401

from app import runs, signin, sites

ACCOUNT = {"kind": "service", "domain": "HOSPITAL", "user": "svc-citrix", "password": "not-a-real-one"}

# A clock that the test moves on, as Node would else wait for the timers.
CLOCK = """
  let now = 1_000_000_000_000;
  let jobs = [];
  Date.now = () => now;
  globalThis.setTimeout = (work, wait) => (jobs.push({ work, at: now + wait }), jobs.at(-1));
  globalThis.clearTimeout = (job) => (jobs = jobs.filter((one) => one !== job));
  const settle = async () => { for (let i = 0; i < 50; i++) await null; };
  const later = async (minutes) => {
    now += minutes * 60000;
    const due = jobs.filter((job) => job.at <= now);
    jobs = jobs.filter((job) => job.at > now);
    due.forEach((job) => job.work());
    await settle();
  };
  const told = [];
  m.onIdentity((reason) => told.push(reason));
"""


def identity(code: str, given: Any = None) -> Any:
    return js("identity.js", CLOCK + code, given)


@pytest.mark.parametrize(
    ("text", "domain", "user"),
    [
        (r"HOSPITAL\svc-citrix", "HOSPITAL", "svc-citrix"),
        (r"  HOSPITAL\svc citrix ", "HOSPITAL", "svc citrix"),
        ("dana@hospital.example", "hospital.example", "dana"),
        (r"HOSPITAL\dana@hospital.example", "hospital.example", "dana"),
        ("dana", "", "dana"),
        ("dana@", "", "dana@"),
        (r"\dana", "", r"\dana"),
        ("", "", ""),
    ],
)
def test_a_pasted_name_is_split(text: str, domain: str, user: str) -> None:
    assert js("identity.js", "return m.splitName(d)", text) == {"domain": domain, "user": user}


@pytest.mark.parametrize(
    ("domain", "name"),
    [
        ("HOSPITAL", r"HOSPITAL\dana"),
        ("hospital.example", "dana@hospital.example"),
        (".", r".\dana"),
    ],
)
def test_the_name_that_is_sent(domain: str, name: str) -> None:
    assert js("identity.js", "return m.joinName(d, 'dana')", domain) == name
    assert sites.check_windows_name(name) == name


def test_the_page_and_the_server_accept_the_same_names() -> None:
    names = [
        r"A\b",
        r"A\b c",
        r"A B\c",
        "a@b",
        "a@b.c",
        "a b@c",
        "a@b@c",
        r"A\b\c",
        r"A\b@c",
        "A/b",
        "a",
        "",
        "\\",
    ]
    names += [rf"A\b{sign}" for sign in "/[]:;|=,+*?<>\"$_-.'()"] + [
        rf"A{sign}\b" for sign in '@/[]:;|=,+*?<>"$_-.'
    ]
    names += ["A\\b\tc", "A\\b\u00a0c", "A\\b\u200bc", "A\\jos\u00e9", "A\\" + "b" * 254, "A\\" + "b" * 255]

    def server(name: str) -> bool:
        try:
            return sites.check_windows_name(name) == name
        except sites.Invalid:
            return False

    assert js("identity.js", "return d.map(m.windowsName)", names) == [server(name) for name in names]


@pytest.mark.parametrize(
    ("change", "wrong"),
    [
        ({}, []),
        ({"domain": "hospital.example"}, []),
        ({"user": "svc citrix"}, []),
        ({"domain": ""}, ["domain"]),
        ({"domain": r"HOSPITAL\x"}, ["domain"]),
        ({"domain": "HOSPITAL 1"}, ["domain"]),
        ({"user": ""}, ["user"]),
        ({"user": "a/b"}, ["user"]),
        ({"domain": "hospital.example", "user": "svc citrix"}, ["user"]),
        ({"password": ""}, ["password"]),
        ({"domain": "", "user": "", "password": ""}, ["domain", "password", "user"]),
    ],
)
def test_each_mistake_is_told_at_its_field(change: dict[str, str], wrong: list[str]) -> None:
    found = js("identity.js", "return m.accountErrors(d)", ACCOUNT | change)
    assert sorted(found) == wrong and all(text.endswith(".") for text in found.values())


def test_the_password_is_only_given_for_a_request() -> None:
    shown, taken = identity("m.holdAccount(d); return [m.heldAccount(), m.takeAccount()]", ACCOUNT)
    assert shown["username"] == r"HOSPITAL\svc-citrix" and "password" not in shown
    assert taken == {"id": shown["id"], "username": shown["username"], "password": ACCOUNT["password"]}


def test_it_is_forgotten_after_an_hour_without_use() -> None:
    code = """
      m.holdAccount(d);
      await later(59);
      m.takeAccount();
      await later(59);
      const kept = !!m.heldAccount();
      await later(1);
      return [kept, m.heldAccount(), m.takeAccount(), m.goneReason(), told];
    """
    assert identity(code, ACCOUNT) == [True, None, None, "time", ["", "time"]]


def test_it_is_forgotten_when_the_timer_slept_with_the_computer() -> None:
    code = "m.holdAccount(d); now += 61 * 60000; return [m.takeAccount(), m.goneReason()]"
    assert identity(code, ACCOUNT) == [None, "time"]


def test_it_is_forgotten_when_the_page_is_left() -> None:
    code = """
      const left = [];
      globalThis.addEventListener = (name, work) => name === "pagehide" && left.push(work);
      const page = await import(d.url);
      page.holdAccount(d.account);
      left.forEach((work) => work());
      return [left.length, page.heldAccount()];
    """
    url = (JS / "identity.js").as_uri() + "?again"
    assert identity(code, {"url": url, "account": ACCOUNT}) == [1, None]


BLOCKED = "This account was refused too often. To avoid locking it out, it is not tried again until 2026-12-01 10:00 UTC."
DURING = "The account was refused during the run. The remaining checks were not run."


def test_the_words_for_a_refusal_are_those_of_the_server() -> None:
    assert DURING in Path(runs.__file__).read_text("utf-8")
    words = BLOCKED.removeprefix("This account").split(" until")[0]
    assert words in Path(signin.__file__).read_text("utf-8")
    texts = [signin.REFUSED, f"Not tried. {signin.REFUSED}", signin.REFUSED_BEFORE, DURING]
    texts.append("The profile could not be read: The file server refused the user name or password")
    others = [
        None,
        "",
        BLOCKED,
        f"Not tried. {BLOCKED}",
        "Cancelled",
        "Citrix Cloud refused the API client. Nothing else was tried.",
        signin.CLOUD_REFUSED_BEFORE,
        "The password could not be checked on srv1: No answer within 30 seconds",
        "The request is not valid",
        "The profile could not be read: The folder does not exist",
    ]
    found = js("identity.js", "return d.map(m.isRefusal)", texts + others)
    assert found == [True] * len(texts) + [False] * len(others)
    until = datetime(2026, 12, 1, 10, tzinfo=UTC).timestamp() * 1000
    client = BLOCKED.replace("This account", "This API client")
    told = [BLOCKED, f"Not tried. {BLOCKED}", signin.REFUSED, client]
    assert js("identity.js", "return d.map(m.blockedUntil)", told) == [until, until, 0, 0]


def answer(ok: bool, message: str, target: str = "srv1") -> dict[str, Any]:
    return {"target": target, "how": "x", "ok": ok, "message": message}


@pytest.mark.parametrize(
    ("said", "kept"),
    [
        ({"error": signin.REFUSED}, False),
        ({"error": BLOCKED}, True),
        ({"error": "The app did not answer."}, True),
        ([answer(False, f"Not tried. {signin.REFUSED}")], False),
        ([answer(True, "Connected"), answer(False, "The server name could not be found")], True),
        ([answer(True, "Connected"), answer(False, BLOCKED, "Citrix Cloud")], True),
    ],
)
def test_a_refused_account_is_forgotten_at_once(said: Any, kept: bool) -> None:
    code = """
      m.holdAccount(d.account);
      const { id } = m.takeAccount();
      m.answered(id, d.said.error ? new Error(d.said.error) : d.said);
      return [!!m.heldAccount(), m.goneReason()];
    """
    assert identity(code, {"account": ACCOUNT, "said": said}) == [kept, "" if kept else "refused"]


def test_a_late_refusal_leaves_a_newer_account_alone() -> None:
    code = """
      m.holdAccount(d);
      const { id } = m.takeAccount();
      m.holdAccount({ ...d, password: "another" });
      m.answered(id, new Error("The user name or password was refused. Nothing else was tried."));
      return !!m.heldAccount();
    """
    assert identity(code, ACCOUNT) is True


def test_the_same_account_entered_again_during_a_run_is_still_forgotten() -> None:
    code = """
      m.holdAccount(d.account);
      m.answered(m.takeAccount().id, { run: "r1", site_id: 7 });
      m.holdAccount(d.account);
      m.runEnded("r1", d.text);
      return !!m.heldAccount();
    """
    assert identity(code, {"account": ACCOUNT, "text": DURING}) is False


def test_a_blocked_account_is_kept_and_says_until_when() -> None:
    code = """
      now = Date.parse("2026-12-01T09:30:00Z");
      m.holdAccount(d.account);
      const seen = [];
      const look = () => seen.push(m.blockedText(m.heldAccount()));
      look();
      m.answered(m.heldAccount().id, new Error(d.text));
      look();
      m.holdAccount({ ...d.account, password: "another" }); // the server blocks the name
      look();
      m.holdAccount({ ...d.account, user: "other" });
      look();
      m.holdAccount(d.account);
      m.answered(m.heldAccount().id, d.rows);
      look();
      await later(31);
      look();
      return [seen, told, m.goneReason()];
    """
    rows = [
        answer(False, "x")
        | {"account": "windows", "code": "blocked", "tried": False, "until": "2026-12-01T10:00:00+00:00"}
    ]
    seen, told, gone = identity(code, {"account": ACCOUNT, "text": BLOCKED, "rows": rows})
    assert [bool(text) for text in seen] == [False, True, True, False, True, False]
    assert seen[1].startswith("Refused too often. Not tried again until ")
    assert told == ["", "blocked", "", "", "", "blocked", "blocked"]
    assert gone == ""


@pytest.mark.parametrize(
    ("status", "message", "kept"),
    [
        ("failed", DURING, False),
        ("failed", signin.REFUSED, False),
        ("done", None, True),
        ("cancelled", "Cancelled", True),
    ],
)
def test_a_run_is_watched_until_it_ends(status: str, message: str | None, kept: bool) -> None:
    code = """
      const row = { id: "r1", status: "running", message: null };
      const asked = [];
      globalThis.fetch = async (path, { body }) => {
        asked.push([path, body ?? null]);
        if (asked.length === 2) throw new TypeError("away");
        return { ok: true, status: 200, json: async () => [row] };
      };
      m.holdAccount(d.account);
      m.answered(m.takeAccount().id, { run: "r1", site_id: 7 });
      for (let i = 0; i < 3; i++) await later(0.5);
      const during = !!m.heldAccount();
      Object.assign(row, d.end);
      for (let i = 0; i < 3; i++) await later(0.5);
      return [during, !!m.heldAccount(), asked.length, asked[0]];
    """
    given = {"account": ACCOUNT, "end": {"status": status, "message": message}}
    assert identity(code, given) == [True, kept, 4, ["/api/runs?site_id=7&limit=20", None]]


def test_the_page_of_the_run_tells_it_too() -> None:
    code = """
      m.holdAccount(d.account);
      m.answered(m.takeAccount().id, { run: "r1", site_id: 7 });
      m.runEnded("another", d.text);
      const other = !!m.heldAccount();
      m.runEnded("r1", d.text);
      return [other, !!m.heldAccount()];
    """
    assert identity(code, {"account": ACCOUNT, "text": DURING}) == [True, False]


def test_an_account_typed_elsewhere_is_known_as_the_same() -> None:
    code = """
      m.holdAccount(d);
      const own = m.heldAccount().id;
      return [m.sameAccount("hospital\\\\SVC-citrix", d.password) === own,
        m.sameAccount("HOSPITAL\\\\svc-citrix", "x"), m.sameAccount("HOSPITAL\\\\other", d.password)];
    """
    assert identity(code, ACCOUNT) == [True, None, None]


CHOICES = """
  globalThis.window = { addEventListener() {} };
  const s = await import(d.url);
  return s.choices(d.kind, d.given).map(([id]) => id);
"""


@pytest.mark.parametrize(
    ("kind", "given", "order"),
    [
        ("windows", {}, ["typed"]),
        ("windows", {"saved": "A\\b"}, ["saved", "typed"]),
        ("windows", {"working": True}, ["working", "typed"]),
        (
            "windows",
            {"working": True, "saved": "A\\b", "optional": "x"},
            ["working", "saved", "typed", "none"],
        ),
        ("cloud", {"working": True, "saved": "id"}, ["saved", "typed"]),
    ],
)
def test_the_working_account_comes_first_but_never_for_citrix_cloud(
    kind: str, given: dict[str, Any], order: list[str]
) -> None:
    if given.get("working"):
        given = given | {"working": {"kind": "domain", "username": r"HOSPITAL\dana"}}
    data = {"url": (JS / "signin.js").as_uri(), "kind": kind, "given": given}
    assert js("identity.js", CHOICES, data) == order
