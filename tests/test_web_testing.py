"""What the page says about a test: the green check, or a window with what failed and what to do."""

from typing import Any

import pytest
from test_web_identity import identity
from test_web_logic import js, pytestmark  # noqa: F401

from app.signin import REFUSED

WINRM, SMB = "Remote management (WinRM)", "File share (SMB)"


def line(target: str, code: str | None = None, **more: Any) -> dict[str, Any]:
    tried = code not in ("skipped", "blocked", "no_account", "no_server", "time")
    return {
        "target": target,
        "how": WINRM,
        "ok": code is None,
        "tried": tried,
        "code": code,
        "account": "windows",
        "message": "M",
        "until": None,
    } | more


CLOUD = {"account": "cloud", "how": "HTTPS"}
PING = {"account": None, "how": "Ping"}


def verdict(rows: list[dict[str, Any]], only: bool = False) -> tuple[bool, str]:
    code = "const v = m.verdict(d.rows, { accountOnly: d.only }); return [v.good, v.text];"
    good, text = js("testing.js", code, {"rows": rows, "only": only})
    return good, text


@pytest.mark.parametrize(
    ("rows", "only", "text"),
    [
        ([line("a"), line("b")], False, "Account and servers work"),
        ([line("a")], True, "Account works"),
        ([line("a"), line("Citrix Cloud", **CLOUD)], False, "Accounts and servers work"),
        ([line("Citrix Cloud", **CLOUD)], False, "API client works"),
        ([line("Citrix Cloud", **CLOUD), line("a", **PING)], False, "API client and addresses work"),
    ],
)
def test_green_only_claims_what_was_tested(rows: list[Any], only: bool, text: str) -> None:
    assert verdict(rows, only) == (True, text)


@pytest.mark.parametrize(
    ("rows", "text"),
    [
        ([], "nothing to test"),
        ([line("a"), line("b", "unreachable")], "The account works, but b did not work."),
        ([line("a", "password"), line("b", "skipped")], "a refused the user name or password"),
        ([line("a", "blocked", until="2026-01-02T03:04:00+00:00")], "is not tried again until "),
        ([line("a", "account"), line("b", "skipped")], "a did not accept the account, so it was not tried"),
        ([line("a", "password", tried=False), line("b", "skipped")], "refused a moment ago"),
        (
            [line("Citrix Cloud", "password", tried=False, **CLOUD)],
            "This API client was refused a moment ago",
        ),
        ([line("a", "no_account"), line("x", "no_account", **PING)], "so 2 servers and addresses were not"),
        ([line("a", "denied"), line("b")], "password are right, but the account lacks rights on a."),
        ([line("a", "timeout"), line("b", "skipped")], "no server could check the password"),
        ([line("a", "no_account"), line("b", "no_account")], "No Windows account was given, so 2 servers"),
        ([line("X\\y", "no_server")], "the account was not tested"),
        ([line("a"), line("b", "time")], "took too long"),
        ([line("a"), line("b", "server_refused")], "The account works, but b did not work."),
        ([line("Citrix Cloud", "password", **CLOUD)], "Citrix Cloud refused the API client."),
        ([line("a"), line("p", "timeout", **PING)], "The account works, but p did not work."),
        ([line("a")] + [line(f"s{n}", "closed") for n in range(5)], "s0, s1, s2 and 2 more did not work"),
    ],
)
def test_anything_else_is_not_green_and_says_why(rows: list[Any], text: str) -> None:
    good, said = verdict(rows)
    assert good is False
    assert text in said


@pytest.mark.parametrize(
    ("row", "text"),
    [
        (line("a", "name"), "DNS"),
        (line("a", "closed"), "5985"),
        (line("a", "timeout", how=SMB), "445"),
        (line("a", "timeout", **PING), "firewalls block ping"),
        (line("a:443", "closed", account=None, how="TCP"), "port"),
        (line("a", "tls"), "certificate"),
        (line("a", "denied"), "administrator"),
        (line("a", "denied", how=SMB), "read access"),
        (line("a", "share", how=SMB), "share path"),
        (line("a", "password"), "password"),
        (line("Citrix Cloud", "password", **CLOUD), "client ID"),
        (line("a", "account"), "Active Directory"),
        (line("a", "no_domain", how=SMB), "domain controller"),
        (line("a", "protocol"), "port 5985"),
    ],
)
def test_each_failure_says_what_to_do_next(row: dict[str, Any], text: str) -> None:
    assert text in js("testing.js", "return m.advice(d);", row)


def test_a_cloud_site_without_servers_needs_no_windows_account() -> None:
    code = "return d.map((config) => m.asksWindows(config));"
    given = [{"cloud_connectors": [], "license_server": "", "tcp_targets": [1]}, {"license_server": "lic1"}]
    assert js("testing.js", code, given) == [False, True]


# A page as far as testControl needs one. Elements keep their children and remember nothing else.
PAGE = """
  class Node {
    constructor(name) { this.name = name; this.kids = []; this.on = {}; this.isConnected = true; }
    get childNodes() { return this.kids; }
    append(...kids) { this.kids.push(...kids); }
    replaceChildren(...kids) { this.kids = kids; }
    setAttribute() {}
    removeAttribute() {}
    addEventListener(name, work) { this.on[name] = work; }
    remove() { this.isConnected = false; }
    focus() {}
    showModal() { windows.push(this); }
    close() {}
    get text() { return this.kids.map((kid) => kid.text ?? String(kid)).join(""); }
  }
  const windows = [];
  globalThis.Node = Node;
  globalThis.document = {
    body: new Node("body"),
    createElement: (name) => new Node(name),
    createElementNS: (_, name) => new Node(name),
    createTextNode: (text) => ({ text }),
  };
"""


def control(code: str, given: Any = None) -> Any:
    return js("testing.js", PAGE + code, given)


def test_the_button_shows_green_beside_it_or_one_window() -> None:
    code = """
      let rows = d.good;
      const test = m.testControl("Test", { title: "T", ask: async () => rows });
      await test.start();
      const first = [test.result.text, windows.length];
      test.changed();
      const cleared = test.result.text;
      rows = d.bad;
      await test.start();
      const second = [test.result.text, windows.length];
      rows = null;
      await test.start();
      return [first, cleared, second, [test.result.text, windows.length]];
    """
    given = {"good": [line("a")], "bad": [line("a", "password")]}
    assert control(code, given) == [["Account and servers work", 0], "", ["", 1], ["", 1]]


@pytest.mark.parametrize(
    ("row", "text"),
    [
        (line("a", "blocked"), "Check the password with Windows"),
        (line("Citrix Cloud", "blocked", **CLOUD), "Check the client before"),
    ],
)
def test_the_window_for_a_blocked_account_says_what_to_do_once(row: dict[str, Any], text: str) -> None:
    code = """
      await m.testControl("Test", { title: "T", ask: async () => [d, d] }).start();
      return windows[0].text;
    """
    assert control(code, row).count(text) == 1


def test_a_late_answer_for_older_input_is_not_shown() -> None:
    code = """
      let done;
      let asked = 0;
      const ask = () => (asked++, new Promise((go) => (done = go)));
      const test = m.testControl("Test", { title: "T", ask });
      const running = test.start();
      await test.start();
      test.changed();
      done(d);
      await running;
      return [asked, test.result.text, windows.length];
    """
    asked, text, windows = control(code, [line("a")])
    assert (asked, windows) == (1, 0)
    assert "changed during the test" in text


def test_a_refusal_that_forgets_the_account_still_shows_its_window() -> None:
    code = """
      let test;
      const ask = async () => (test.changed("refused"), d);
      test = m.testControl("Test", { title: "T", ask });
      await test.start();
      return [test.result.text, windows.length];
    """
    assert control(code, [line("a", "password")]) == ["", 1]


# What the test tells "Working as" --------------------------------------------------------------
@pytest.mark.parametrize(
    ("rows", "kept"),
    [
        ([line("a", "password", message="The server refused the user name or password")], False),
        ([line("a", "account")], False),
        ([line("a", "password", tried=False)], False),
        ([line("a", "blocked", until="2099-01-02T03:04:00+00:00")], True),
        ([line("a"), line("b", "server_refused")], True),
        ([line("a", "timeout"), line("b", "skipped", message=f"Not tried. {REFUSED}")], True),
        ([line("a"), line("Citrix Cloud", "password", **CLOUD)], True),
    ],
)
def test_only_a_refused_account_is_forgotten(rows: list[Any], kept: bool) -> None:
    code = """
      m.holdAccount({ kind: "domain", domain: "HOSPITAL", user: "x", password: "made-up" });
      m.answered(m.heldAccount().id, d);
      return Boolean(m.heldAccount());
    """
    assert identity(code, rows) is kept


@pytest.mark.parametrize(
    ("kinds", "last", "start", "first"),
    [
        ([], "", "other", "other"),
        (["demo"], "0", "other", "other"),
        (["demo", "onprem"], "", "1", "1"),
        (["onprem", "cloud"], "1", "1", "0"),
        (["onprem", "cloud"], "", "", ""),
    ],
)
def test_where_an_account_can_be_tested(kinds: list[str], last: str, start: str, first: str) -> None:
    sites = [{"id": n, "name": f"S{n}", "kind": kind} for n, kind in enumerate(kinds)]
    code = "return m.testPlaces(d.sites, d.last);"
    found = js("identity.js", code, {"sites": sites, "last": last})
    assert (found["start"], found["options"][0][0]) == (start, first)
    assert found["options"][-1] == ["other", "Another server"]


# The dialog --------------------------------------------------------------------------------------
# What it needs beyond PAGE: attributes, a few selectors, and a server that answers when told to.
DIALOG = (
    PAGE
    + """
  const deep = (node) => [node, ...(node.kids ?? []).flatMap(deep)].filter((one) => one instanceof Node);
  const is = {
    "input:checked": (one) => one.type === "radio" && one.checked,
    "[aria-invalid=true]": (one) => one["aria-invalid"] === "true",
  };
  Object.assign(Node.prototype, {
    value: "",
    setAttribute(name, value) { this[name] = value; },
    removeAttribute(name) { delete this[name]; },
    querySelector(which) { return deep(this).find(is[which]) ?? null; },
    closest() { return null; },
    close() { deep(this).forEach((one) => (one.isConnected = false)); this.on.close?.(); },
  });
  const texts = { classList: { add() {}, remove() {} } };
  document.getElementById = () => texts;
  let answer;
  const sent = [];
  globalThis.fetch = async (path, { body }) => {
    if (path !== "/api/account/test") throw new TypeError("away");
    sent.push(JSON.parse(body));
    const [status, said] = await new Promise((go) => (answer = (...reply) => go(reply)));
    return { ok: status === 200, status, json: async () => said };
  };
  const settle = () => new Promise((go) => setTimeout(go, 20));
  const box = m.identityDialog();
  const named = (name) => deep(box).find((one) => one.name === name && one.on.input);
  const button = (text) => deep(box).find((one) => one.type === "button" && one.text === text);
  const kind = (id) => {
    const radios = deep(box).filter((one) => one.type === "radio");
    radios.forEach((one) => (one.checked = one.value === id));
    radios.find((one) => one.checked).on.change();
  };
  const type = (name, value) => {
    named(name).value = value;
    const target = named(name);
    for (const one of deep(box))
      if (deep(one).includes(target)) one.on.input?.({ type: "input", target });
  };
  const errors = () => deep(box).filter((one) => one.class === "field-error").map((one) => one.textContent);
  const save = () => deep(box).find((one) => one.id === "identity-form").on.submit({ preventDefault() {} });
  const enter = (password) => {
    kind("domain");
    type("domain", "HOSPITAL");
    type("username", "dana");
    type("password", password);
    type("test-server", "nosuch.invalid");
  };
  const fields = () => ["username", "password"].map((name) => named(name).value);
"""
)
REFUSAL = line("nosuch.invalid", "password")


def in_dialog(code: str, given: Any = None) -> Any:
    end = "\n const done = await (async () => {" + code + "})(); m.forget(); return done;"
    return js("identity.js", DIALOG + end, given)


@pytest.mark.parametrize("reply", [[200, [REFUSAL]], [422, {"message": REFUSED}]])
def test_an_account_saved_during_its_test_is_forgotten_when_refused(reply: list[Any]) -> None:
    code = """
      enter("made-up");
      button("Test account").on.click();
      await settle();
      save();
      const before = Boolean(m.heldAccount());
      const told = [];
      m.onIdentity((reason) => told.push(reason));
      answer(...d);
      await settle();
      return [before, m.heldAccount(), [...told], sent[0].windows, windows.length];
    """
    account = {"username": "HOSPITAL\\dana", "password": "made-up"}
    assert in_dialog(code, reply) == [True, None, ["refused"], account, 1]


def test_a_refused_password_is_cleared_and_a_newly_typed_one_is_not() -> None:
    code = """
      enter("made-up");
      button("Test account").on.click();
      await settle();
      if (d.newer) type("password", "another");
      answer(200, d.rows);
      await settle();
      return [fields(), errors().join(""), windows.length];
    """
    same = in_dialog(code, {"rows": [REFUSAL]})
    assert same == [["dana", ""], "This password was refused. Enter it again.", 2]
    assert in_dialog(code, {"rows": [REFUSAL], "newer": True}) == [["dana", "another"], "", 1]
    fields, error, opened = in_dialog(code, {"rows": [line("nosuch.invalid", "account")]})
    assert (fields[1], opened) == ("", 2) and "did not accept this account" in error


def test_a_blocked_account_stays_in_the_dialog() -> None:
    code = """
      enter("made-up");
      button("Test account").on.click();
      await settle();
      answer(200, [d]);
      await settle();
      return [fields(), errors().join(""), windows.length];
    """
    row = line("nosuch.invalid", "blocked", until="2099-01-02T03:04:00+00:00")
    assert in_dialog(code, row) == [["dana", "made-up"], "", 2]


def test_a_mistake_in_an_older_server_name_is_not_shown_at_the_new_one() -> None:
    code = """
      enter("made-up");
      button("Test account").on.click();
      await settle();
      if (d) type("test-server", "other.invalid");
      answer(400, { message: "controllers: the name is wrong" });
      await settle();
      return errors().join("");
    """
    assert in_dialog(code) == "The name is wrong"
    assert in_dialog(code, True) == ""
