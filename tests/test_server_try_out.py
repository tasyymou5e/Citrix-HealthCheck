"""The test buttons: a typed site, and a typed account on one server. Nothing is saved by either."""

import threading
import time

import pytest
from psycopg.types.json import Jsonb
from test_server_kit import ACCOUNT, PASSWORD, gone, kit, refused, replace_module  # noqa: F401

import app.connect
from app.connect import one_proof, smb
from app.connect.smb import NOT_FOUND
from app.models import CloudCredential, RemoteError, Secret
from app.routes import core
from app.routes.deps import Caller
from app.signin import REFUSED_BEFORE, SignInBlocked, SignInRepeated

# ruff: noqa: F811

CLIENT = {"client_id": "id-1", "client_secret": PASSWORD}
DENIED = "The account signed in but may not use remote management there"


def denied() -> RemoteError:
    return RemoteError("denied", DENIED)


def try_site(kit, kind="onprem", windows=ACCOUNT, cloud=None, site_id=None, **config):
    if kind == "onprem":
        config = {"controllers": ["ddc1", "ddc2"]} | config
    body = {"kind": kind, "name": "New", "config": config, "windows": windows, "cloud": cloud}
    return kit.client.post("/api/sites/test", json=body | {"site_id": site_id})


def try_account(kit, windows=ACCOUNT, **where):
    return kit.client.post("/api/account/test", json={"windows": windows} | where)


def codes(answer):
    assert answer.status_code == 200, answer.text
    return {
        row["target"]: row["code"] if row["tried"] else f"not tried: {row['code']}" for row in answer.json()
    }


def fake_cloud(monkeypatch, error=None):
    class CloudClient:
        def __init__(self, site, credential, **_):
            pass

        def sign_in(self):
            if error:
                raise error

    replace_module(monkeypatch, app.connect, "cloud", CloudClient=CloudClient)


# A site as it stands in the form ---------------------------------------------------------------
def test_an_unsaved_site_works_and_nothing_is_saved(kit):
    answer = try_site(kit, storefront_servers=["sf1"])
    assert codes(answer) == {"ddc1": None, "ddc2": None, "sf1": None}
    assert all(row["ok"] and row["tried"] and row["account"] == "windows" for row in answer.json())
    assert kit.sql("SELECT * FROM sites") == [] and kit.sql("SELECT * FROM accounts") == []
    assert {script for _, script in kit.remote.calls} == {"whoami"}
    assert [host for host, _ in kit.remote.calls].count("ddc1") == 1


def test_each_test_is_in_the_audit_trail_without_the_password(kit):
    kit.remote.answers["ddc2"] = gone()
    try_site(kit)
    (before,), (after,) = kit.events("site.tested"), kit.events("site.test_result")
    assert before["site_id"] is None and before["account"] == ACCOUNT["username"]
    assert before["detail"] == {"name": "New", "settings": "As typed in the form, not saved"}
    assert after["detail"]["outcome"] == "Not everything worked"
    assert (after["detail"]["tested"], after["detail"]["failed"]) == (2, 1)
    try_account(kit, server="srv9")
    (before,), (after,) = kit.events("account.tested"), kit.events("account.test_result")
    assert before["detail"] == {"server": "srv9"} and before["account"] == ACCOUNT["username"]
    assert after["detail"]["outcome"] == "Everything answered"
    assert PASSWORD not in str(kit.sql("SELECT * FROM audit"))


def test_one_server_down_is_named(kit):
    kit.remote.answers["ddc1"] = gone()
    assert codes(try_site(kit)) == {"ddc1": "unreachable", "ddc2": None}


def test_a_refused_password_goes_to_one_server_and_is_counted(kit):
    kit.remote.answers = dict.fromkeys(("ddc1", "ddc2", "sf1"), refused())
    answer = try_site(kit, storefront_servers=["sf1"])
    assert codes(answer) == {"ddc1": "password", "ddc2": "not tried: skipped", "sf1": "not tried: skipped"}
    assert len(kit.remote.calls) == 1
    assert len(kit.sql("SELECT * FROM logon_refusals")) == 1
    (failed,) = kit.events("logon.failed")
    assert failed["site_id"] is None and failed["detail"]["target"] == "ddc1"


def test_a_blocked_account_is_not_tried_and_the_time_is_given(kit):
    kit.remote.answers = dict.fromkeys(("ddc1", "ddc2"), refused())
    try_site(kit)
    try_account(kit, server="ddc1")
    kit.remote.calls.clear()
    for answer in (try_site(kit), try_account(kit, server="other")):
        assert set(codes(answer).values()) == {"not tried: blocked"}
        assert all(row["until"] for row in answer.json())
    assert kit.remote.calls == []


def test_an_account_without_rights_is_not_a_wrong_password(kit):
    kit.remote.answers = {"ddc1": denied(), "ddc2": denied()}
    assert codes(try_site(kit)) == {"ddc1": "denied", "ddc2": "denied"}
    assert codes(try_account(kit, server="ddc1")) == {"ddc1": "denied"}
    assert kit.sql("SELECT * FROM logon_refusals") == []


def test_one_server_that_refuses_a_good_account_is_not_the_account(kit):
    kit.remote.answers["ddc2"] = refused()
    assert codes(try_site(kit)) == {"ddc1": None, "ddc2": "server_refused"}
    assert kit.sql("SELECT * FROM logon_refusals") == []


def test_when_no_server_answers_the_account_is_not_judged(kit):
    kit.remote.answers = {"ddc1": gone(), "ddc2": gone()}
    assert codes(try_site(kit)) == {"ddc1": "unreachable", "ddc2": "unreachable"}


def test_an_account_with_no_server_to_try_is_never_a_success(kit):
    (row,) = try_site(kit, controllers=[]).json()
    assert (row["ok"], row["tried"], row["code"]) == (False, False, "no_server")
    assert try_site(kit, controllers=[], windows=None).json() == []


def test_servers_without_an_account_are_not_tried(kit):
    assert set(codes(try_site(kit, windows=None)).values()) == {"not tried: no_account"}
    assert kit.remote.calls == []


def test_an_invalid_form_is_refused_before_anything_is_tried(kit):
    answer = try_site(kit, controllers=["not a name!"])
    assert answer.status_code == 400 and answer.json()["message"].startswith("controllers: ")
    assert try_site(kit, windows={"username": "svc", "password": PASSWORD}).status_code == 400
    assert try_site(kit, "cloud", cloud=CLIENT).json()["message"].startswith("cloud_customer_id: ")
    assert kit.remote.calls == [] and kit.events("site.tested") == []


def test_sample_data_has_nothing_to_test(kit):
    answer = try_site(kit, "demo")
    assert answer.status_code == 400 and "needs no account" in answer.json()["message"]
    site = kit.site("demo", "Sample")
    assert try_account(kit, site_id=site).status_code == 400
    assert kit.remote.calls == []


# A saved account -------------------------------------------------------------------------------
def test_a_saved_account_never_goes_to_servers_that_are_not_saved(kit):
    saved = {"saved": True}
    site = kit.site()
    body = {"username": ACCOUNT["username"], "secret": PASSWORD}
    assert kit.client.put(f"/api/sites/{site}/accounts/windows", json=body).status_code == 200
    assert codes(try_site(kit, windows=saved, site_id=site)) == {"ddc1": None, "ddc2": None}
    kit.remote.calls.clear()
    changes = (
        {"controllers": ["evil"]},
        {"storefront_servers": ["sf1"]},
        {"winrm_transport": "https"},
        {"verify_tls": False},
    )
    for change in changes:
        answer = try_site(kit, windows=saved, site_id=site, **change)
        assert (
            answer.status_code == 409
            and "only sent to the servers that are saved" in answer.json()["message"]
        )
    assert try_site(kit, windows=saved).status_code == 409
    assert try_site(kit, windows=saved, site_id=site + 1).status_code == 404
    assert kit.remote.calls == []
    # A typed account may be tried on the changed servers, and the saved site stays as it was.
    assert codes(try_site(kit, site_id=site, controllers=["ddc3"])) == {"ddc3": None}
    assert kit.client.get(f"/api/sites/{site}").json()["config"]["controllers"] == ["ddc1", "ddc2"]


# Two requests at the same time -----------------------------------------------------------------
def together(kit, first, second):
    """Starts `second` while the server is still busy with `first`."""
    asked, go = threading.Event(), threading.Event()
    lock = kit.state.engine.sign_in._account_lock(ACCOUNT["username"])

    def slow(_script):
        asked.set()
        go.wait(10)
        return refused()

    kit.remote.answers["a"] = slow
    answers = [None, None]

    def ask(number, call):
        answers[number] = call()

    threads = [threading.Thread(target=ask, args=(n, c)) for n, c in enumerate((first, second))]
    threads[0].start()
    assert asked.wait(10) and lock.locked()
    threads[1].start()
    time.sleep(1)  # the second one now waits for the account
    go.set()
    for thread in threads:
        thread.join(20)
    return answers


def test_a_waiting_request_does_not_send_a_password_that_was_just_refused(kit):
    kit.remote.answers["b"] = refused()
    first, second = together(kit, lambda: try_account(kit, server="a"), lambda: try_account(kit, server="b"))
    assert codes(first) == {"a": "password"} and codes(second) == {"b": "not tried: password"}
    assert [host for host, _ in kit.remote.calls] == ["a"]
    assert len(kit.sql("SELECT * FROM logon_refusals")) == 1
    (event,) = kit.events("account.refused")
    assert event["detail"] == {"reason": "The same password was just refused"}
    # A person who asks again later gets another try, up to the limit.
    assert codes(try_account(kit, server="b")) == {"b": "password"}


def test_a_waiting_request_with_a_corrected_password_is_tried(kit):
    right = ACCOUNT | {"password": "another-made-up-one"}
    first, second = together(
        kit, lambda: try_account(kit, server="a"), lambda: try_account(kit, windows=right, server="b")
    )
    assert codes(first) == {"a": "password"} and codes(second) == {"b": None}


def test_a_waiting_site_test_names_the_refusal_once(kit):
    first, second = together(kit, lambda: try_account(kit, server="a"), lambda: try_site(kit))
    assert codes(first) == {"a": "password"}
    assert codes(second) == {"ddc1": "not tried: password", "ddc2": "not tried: skipped"}


# Citrix Cloud ----------------------------------------------------------------------------------
def test_a_cloud_site_tests_the_client_and_the_servers(kit, monkeypatch):
    fake_cloud(monkeypatch)
    given = {"cloud_customer_id": "abc", "cloud_connectors": ["cc1"]}
    assert codes(try_site(kit, "cloud", cloud=CLIENT, **given)) == {"cc1": None, "Citrix Cloud": None}
    only = try_site(kit, "cloud", windows=None, cloud=CLIENT, cloud_customer_id="abc")
    assert codes(only) == {"Citrix Cloud": None}
    missing = try_site(kit, "cloud", windows=None, cloud_customer_id="abc")
    assert codes(missing) == {"Citrix Cloud": "not tried: no_account"}


@pytest.mark.parametrize(
    ("error", "code"),
    [(refused(), "password"), (RemoteError("timeout", "No answer"), "timeout")],
)
def test_a_cloud_client_that_does_not_work(kit, monkeypatch, error, code):
    fake_cloud(monkeypatch, error)
    answer = try_site(kit, "cloud", windows=None, cloud=CLIENT, cloud_customer_id="abc")
    assert codes(answer) == {"Citrix Cloud": code}
    assert answer.json()[0]["account"] == "cloud"


def test_a_cloud_client_that_is_not_tried_is_not_called_a_windows_account(kit):
    """The page reads the words for a refused or blocked Windows account in the message of a run."""
    client = CloudCredential("id-1", Secret(PASSWORD))
    sign_in, caller = kit.state.engine.sign_in, Caller("test", None)
    sign_in._refused(client, caller, None, "Citrix Cloud")
    with pytest.raises(SignInRepeated, match="^Citrix Cloud refused the API client"):
        sign_in._check_repeated(client, caller, None, 0)
    sign_in._refused(client, caller, None, "Citrix Cloud")
    with pytest.raises(SignInBlocked, match="^This API client was refused too often"):
        sign_in.check_limit(client, caller, None)


def test_a_run_after_a_refusal_that_was_just_found_is_a_plain_no(kit, monkeypatch):
    def repeated(*_args, **_named):
        raise SignInRepeated(REFUSED_BEFORE)

    monkeypatch.setattr(kit.state.engine, "start", repeated)
    answer = kit.client.post("/api/runs", json={"site_id": kit.site(), "packs": ["one"], "windows": ACCOUNT})
    assert (answer.status_code, answer.json()["message"]) == (422, REFUSED_BEFORE)


# One account on one server ---------------------------------------------------------------------
def test_an_account_is_tried_on_the_first_server_that_answers(kit):
    site = kit.site()
    assert codes(try_account(kit, site_id=site)) == {"ddc1": None}
    assert [host for host, _ in kit.remote.calls] == ["ddc1"]
    kit.remote.answers["ddc1"] = gone()
    assert codes(try_account(kit, site_id=site)) == {"ddc1": "unreachable", "ddc2": None}


def test_a_refused_account_is_tried_on_one_server_only(kit):
    site = kit.site()
    kit.remote.answers = {"ddc1": refused(), "ddc2": refused()}
    assert codes(try_account(kit, site_id=site)) == {"ddc1": "password"}
    assert [host for host, _ in kit.remote.calls] == ["ddc1"]


def test_an_account_test_needs_one_place_and_a_typed_password(kit):
    site = kit.site()
    empty = kit.sql(
        "INSERT INTO sites (name, kind, config, thresholds) VALUES ('Empty', 'cloud', %s, %s) RETURNING id",
        Jsonb({}),
        Jsonb({}),
    )[0]["id"]
    assert try_account(kit).status_code == 400
    assert try_account(kit, site_id=site, server="a").status_code == 400
    assert try_account(kit, server="a b").status_code == 400
    assert try_account(kit, server="").status_code == 400
    assert try_account(kit, site_id=empty).status_code == 400
    assert try_account(kit, windows={"saved": True}, site_id=site).status_code == 422
    assert kit.remote.calls == []


# What a server says about the account ----------------------------------------------------------
@pytest.mark.parametrize("status", [0xC0000234, 0xC0000193, 0xC0000224, 0xC0000072])
def test_a_locked_or_expired_account_is_a_refusal_but_not_a_wrong_password(kit, status):
    kit.remote.answers["ddc1"] = RemoteError("auth", smb.REFUSED[status])
    answer = try_site(kit)
    assert codes(answer) == {"ddc1": "account", "ddc2": "not tried: skipped"}
    assert codes(try_account(kit, server="ddc1")) == {"ddc1": "account"}
    assert len(kit.sql("SELECT * FROM logon_refusals")) == 2


@pytest.mark.parametrize(("number", "code"), [(-1765328366, "account"), (-1765328360, "password")])
def test_the_domain_too_can_say_that_the_account_is_locked(kit, monkeypatch, number, code):
    class KerberosError(Exception):
        err_code = number

    def ask(*_args, **_how):
        raise KerberosError

    monkeypatch.setattr(one_proof.spnego, "client", ask)
    with pytest.raises(RemoteError) as caught:
        one_proof.sign_in_method(core.WindowsCredential("CORP\\svc", core.Secret("x")), "ddc1", "HTTP")
    kit.remote.answers["ddc1"] = caught.value
    assert codes(try_account(kit, server="ddc1")) == {"ddc1": code}


# A fault of the app ------------------------------------------------------------------------------
def test_an_unexpected_fault_on_one_server_is_a_line_of_the_answer(kit):
    kit.remote.answers["ddc1"] = ValueError("odd")
    answer = try_site(kit, tcp_targets=[{"host": "127.0.0.1", "port": 1}])
    assert codes(answer) == {"ddc1": "failed", "ddc2": "not tried: skipped", "127.0.0.1:1": "closed"}
    assert "odd" not in answer.text
    assert kit.events("site.test_result")[0]["detail"]["failed"] == 2
    assert codes(try_account(kit, server="ddc1")) == {"ddc1": "failed"}
    assert len(kit.events("account.test_result")) == 1


def test_a_fault_after_the_proof_leaves_the_other_servers_tested(kit):
    kit.remote.answers["ddc2"] = ValueError("odd")
    assert codes(try_site(kit, storefront_servers=["sf1"])) == {"ddc1": None, "ddc2": "failed", "sf1": None}


# Addresses that are tested from other PCs --------------------------------------------------------
PLACES = {
    "probe_sources": ["pc1"],
    "tcp_targets": [{"host": "epic", "port": 443}, {"host": "gone", "port": 443}],
    "ping_targets": ["gw"],
}


def probe_answer(script):
    if script != "tcp_probe":
        return None
    return [
        {"key": "epic:443", "value": {"times": [1.5, None]}},
        {"key": "gone:443", "error": "The name gone could not be found"},
        {"key": "gw", "value": {"times": [None, None]}},
    ]


def test_addresses_are_tested_from_the_pcs_that_the_site_names(kit, monkeypatch):
    monkeypatch.setattr(core, "_tcp", lambda *_: pytest.fail("Tested from the app"))
    kit.remote.answers["pc1"] = probe_answer
    found = codes(try_site(kit, **PLACES))
    assert found == {
        "ddc1": None,
        "ddc2": None,
        "pc1": None,
        "epic:443 from pc1": None,
        "gone:443 from pc1": "name",
        "gw from pc1": "unreachable",
    }


@pytest.mark.parametrize(
    ("windows", "answer", "code"), [(None, None, "no_account"), (ACCOUNT, gone(), "skipped")]
)
def test_addresses_are_not_tried_when_their_pc_cannot_be_used(kit, windows, answer, code):
    kit.remote.answers["pc1"] = answer
    found = codes(try_site(kit, windows=windows, **PLACES))
    assert {found[f"{name} from pc1"] for name in ("epic:443", "gone:443", "gw")} == {f"not tried: {code}"}


def test_many_addresses_are_asked_in_parts_so_that_the_test_ends_in_time(kit, monkeypatch):
    parts = []

    def answer(script):
        if script == "tcp_probe":
            parts.append(script)
        return None

    def check():
        if parts:
            raise core._TimeUp

    kit.remote.answers["pc1"] = answer
    monkeypatch.setattr(core, "_time_limit", lambda: check)
    monkeypatch.setattr(core, "_together", lambda jobs: [job() for job in jobs])
    many = [{"host": f"h{n}", "port": 443} for n in range(12)]
    found = codes(try_site(kit, probe_sources=["pc1"], tcp_targets=many))
    said = [code for name, code in found.items() if name.endswith("from pc1")]
    assert len(parts) == 1 and len(said) == 12 and said.count("not tried: time") == 7


def test_an_account_refused_while_the_addresses_are_tested_is_said_to_be(kit):
    def answer(script):
        if script == "tcp_probe":
            kit.remote.answers["ddc1"] = refused()
            return refused()
        return None

    kit.remote.answers["pc1"] = answer
    rows = try_site(kit, **PLACES).json()
    assert [row["target"] for row in rows if row["code"] == "password" and row["account"] == "windows"] == [
        "pc1"
    ]
    assert sum(row["code"] == "skipped" and not row["tried"] for row in rows) == 3


# Codes and time ----------------------------------------------------------------------------------
def test_a_long_test_stops_and_says_so(kit, monkeypatch):
    monkeypatch.setattr(core, "TEST_SECONDS", -1)
    answer = try_site(kit, tcp_targets=[{"host": "127.0.0.1", "port": 1}])
    assert set(codes(answer).values()) == {"not tried: time"}
    assert set(codes(try_account(kit, server="a")).values()) == {"not tried: time"}
    assert kit.remote.calls == []


def _caused(error, cause):
    error.__cause__ = cause
    return error


def _status(status):
    error = OSError("x")
    error.ntstatus = status
    return error


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (RemoteError("denied", NOT_FOUND), "share"),
        (denied(), "denied"),
        (_caused(RemoteError("unreachable", "x"), ConnectionRefusedError()), "closed"),
        (_caused(RemoteError("unreachable", "x"), core.socket.gaierror()), "name"),
        (_caused(RemoteError("unreachable", "x"), core.requests.exceptions.SSLError()), "unreachable"),
        (RemoteError("timeout", "x"), "timeout"),
        (RemoteError("protocol", "x"), "protocol"),
        (smb.explain(_status(0xC000005E)), "no_domain"),
        (smb.explain(_status(0xC0000234)), "server_refused"),
        (ValueError("x"), "failed"),
    ],
)
def test_each_reason_has_its_own_code(error, code):
    assert core._code(error) == code
