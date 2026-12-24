"""Refused passwords, stopping a sign-in, what is written down, and messages that name the right box."""

import smtplib
import ssl
import threading
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import requests
from test_reports_notify import MailServer, certificate, trusted  # noqa: F401
from test_server_kit import ACCOUNT, PASSWORD, gone, kit, refused, replace_module  # noqa: F401

import app
from app import audit, notify
from app.models import RemoteError
from app.routes import core

# ruff: noqa: F811


def settled(kit, event, count=1):
    for _ in range(200):
        if len(kit.events(event)) >= count:
            break
        time.sleep(0.03)
    return kit.events(event)


# Stopping a sign-in ---------------------------------------------------------------------
def start(kit, site, **body):
    answer = kit.client.post("/api/runs", json={"site_id": site, "packs": ["one"], "windows": ACCOUNT} | body)
    assert answer.status_code == 201, answer.text
    return answer.json()["id"]


def test_a_run_that_waits_for_the_account_can_be_cancelled(kit):
    site = kit.site()
    with kit.state.engine.sign_in._account_lock(ACCOUNT["username"]):
        run = start(kit, site)
        time.sleep(0.2)
        assert kit.client.post(f"/api/runs/{run}/cancel").status_code == 202
        assert kit.wait(run)["status"] == "cancelled"
    assert kit.remote.calls == []


def test_a_cancelled_run_signs_in_to_no_further_server(kit):
    asked, go_on = threading.Event(), threading.Event()

    def slow(_script):
        asked.set()
        go_on.wait(10)
        return gone()

    kit.remote.answers["ddc1"] = slow
    run = start(kit, kit.site())
    assert asked.wait(10)
    kit.client.post(f"/api/runs/{run}/cancel")
    go_on.set()
    assert kit.wait(run)["status"] == "cancelled"
    assert {host for host, _ in kit.remote.calls} == {"ddc1"}


@pytest.mark.parametrize("answer", [gone(), RemoteError("timeout", "No answer within 30 seconds")])
def test_a_run_cancelled_at_its_last_server_is_cancelled_not_failed(kit, answer):
    asked, go_on = threading.Event(), threading.Event()

    def slow(_script):
        asked.set()
        go_on.wait(10)
        return answer

    kit.remote.answers["ddc1"] = slow
    run = start(kit, kit.site(controllers=["ddc1"]))
    assert asked.wait(10)
    kit.client.post(f"/api/runs/{run}/cancel")
    go_on.set()
    assert kit.wait(run)["status"] == "cancelled"
    assert not kit.state.engine.sign_in._account_lock(ACCOUNT["username"]).locked()


def test_a_cloud_sign_in_that_waits_can_be_cancelled(kit, monkeypatch):
    waiting = threading.Event()

    class CloudClient:
        def __init__(self, site, credential, check_cancelled=None):
            self.check = check_cancelled

        def sign_in(self):
            waiting.set()
            for _ in range(200):
                self.check()
                time.sleep(0.02)

    replace_module(monkeypatch, app.connect, "cloud", CloudClient=CloudClient)
    site = kit.site("cloud", cloud_customer_id="abc")
    run = start(kit, site, windows=ACCOUNT, cloud={"client_id": "id-1", "client_secret": PASSWORD})
    assert waiting.wait(10)
    kit.client.post(f"/api/runs/{run}/cancel")
    assert kit.wait(run)["status"] == "cancelled"


# Syslog after a run started by hand --------------------------------------------------------
@pytest.mark.parametrize("enabled", [True, False])
def test_a_run_started_by_hand_is_sent_to_syslog(kit, monkeypatch, enabled):
    sent = []

    def syslog(conn, settings, run_id):
        sent.append(str(run_id))
        return SimpleNamespace(sent=True, reason=None, detail={})

    replace_module(monkeypatch, app, "notify", send_syslog=syslog)
    kit.client.put("/api/settings", json={"syslog": {"enabled": enabled, "host": "log1"}})
    kit.client.headers["X-Operator"] = "Kim"
    run = kit.run(kit.site())
    if not enabled:
        time.sleep(0.3)
        assert sent == [] and not kit.events("syslog.sent")
        return
    entry = settled(kit, "syslog.sent")[0]
    assert sent == [run["id"]] and entry["operator"] == "Kim" and entry["detail"]["sent"] is True
    assert entry["detail"]["run_id"] == run["id"] and entry["client"] != "scheduler"


# The mail password -------------------------------------------------------------------------
def save_mail(kit, port, secret="wrong-1"):
    body = {"enabled": True, "host": "localhost", "port": port, "tls": "tls", "use_password": True}
    body |= {"from": "app@corp.example", "to": ["a@corp.example"]}
    assert kit.client.put("/api/settings", json={"mail": body}).status_code == 200
    save_password(kit, secret)


def save_password(kit, secret):
    body = {"username": "CORP\\mailer", "secret": secret}
    assert kit.client.put("/api/settings/mail-password", json=body).json()["state"] == "ready"


def send(kit):
    return kit.client.post("/api/settings/mail-test").json()


def test_a_refused_mail_password_is_not_sent_again(kit, certificate, trusted):
    server = MailServer(certificate, "tls", accept_login=False)
    save_mail(kit, server.port)
    kit.client.headers["X-Operator"] = "Kim"
    first = send(kit)
    assert first["sent"] is False and "refused" in first["reason"]
    assert len(server.logins) == 1
    assert kit.sql("SELECT account FROM logon_refusals") == [{"account": "mailer"}]
    failed = kit.events("logon.failed")[0]
    assert failed["operator"] == "Kim" and failed["account"] == "CORP\\mailer"
    tested = kit.events("mail.tested")[0]["detail"]
    assert tested["sent"] is False and "refused" in tested["reason"]
    assert kit.client.get("/api/settings").json()["mail_account"]["state"] == "refused"
    again = send(kit)
    assert again["sent"] is False and "Enter the mail password again" in again["reason"]
    assert len(server.logins) == 1 and len(kit.events("logon.failed")) == 1


def test_a_new_mail_password_clears_the_refusal(kit, certificate, trusted):
    save_mail(kit, MailServer(certificate, "tls", accept_login=False).port)
    assert not send(kit)["sent"]
    good = MailServer(certificate, "tls")
    save_mail(kit, good.port, "right-1")
    assert send(kit)["sent"] is True
    assert kit.events("mail.tested")[-1]["detail"]["sent"] is True


def test_mail_counts_towards_the_same_limit(kit, certificate, trusted):
    for _ in range(2):
        save_mail(kit, MailServer(certificate, "tls", accept_login=False).port)
        assert not send(kit)["sent"]
    third = MailServer(certificate, "tls")
    save_mail(kit, third.port, "right-1")
    answer = send(kit)
    assert not answer["sent"] and "refused too often" in answer["reason"] and third.logins == []


@pytest.mark.parametrize("answer", ["454 later", "534 another way", "538 encryption"])
def test_an_answer_about_something_else_is_not_a_refusal(kit, certificate, trusted, answer):
    save_mail(kit, MailServer(certificate, "tls", refuse={"AUTH": answer}).port)
    assert not send(kit)["sent"]
    assert kit.client.get("/api/settings").json()["mail_account"]["state"] == "ready"
    assert kit.sql("SELECT account FROM logon_refusals") == []


def test_one_attempt_uses_one_way_of_signing_in(monkeypatch):
    tried = []
    server = smtplib.SMTP()
    server.sock = ssl.SSLSocket.__new__(ssl.SSLSocket)
    server.ehlo_resp, server.does_esmtp = b"x", True
    server.esmtp_features = {"auth": " CRAM-MD5 PLAIN LOGIN"}

    def auth(method, _answer, *, initial_response_ok=True):
        tried.append(method)
        raise smtplib.SMTPAuthenticationError(535, b"no")

    monkeypatch.setattr(server, "auth", auth)
    from app.models import Secret

    with pytest.raises(notify._Failed, match="refused"):
        notify._sign_in(server, ("svc", Secret("wrong")))
    server.sock = None
    assert tried == ["PLAIN"]


# Certificates the operator added -------------------------------------------------------------
@pytest.mark.parametrize(
    ("bundle", "verify", "used"),
    [("/certs/own.pem", True, "/certs/own.pem"), (None, True, True), ("/certs/own.pem", False, False)],
)
def test_the_address_test_trusts_the_added_certificates(monkeypatch, bundle, verify, used):
    seen = []
    if bundle:
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", bundle)
    else:
        monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)

    def get(self, url, **how):
        seen.append(how["verify"])
        return SimpleNamespace(close=lambda: None)

    monkeypatch.setattr(requests.Session, "get", get)
    core._web("https://sf1", verify)
    assert seen == [used]


# The daily audit mark --------------------------------------------------------------------------
def damage(kit):
    now = datetime.now(UTC)
    kit.scheduler = kit.state.scheduler
    with kit.state.db.connection() as conn:
        audit.anchor(conn, kit.settings.anchor_dir, now - timedelta(days=1))
    file = next(f for f in kit.settings.anchor_dir.rglob("*") if f.is_file())
    file.write_text("{ damaged")
    return file, now


def test_a_damaged_mark_file_does_not_stop_the_daily_work(kit):
    file, now = damage(kit)
    kit.scheduler.maintain(now)
    assert kit.sent == ["rollup", "purge 30 13"] and kit.events("data.cleaned")
    failed = kit.events("audit.mark_failed")
    assert [f["detail"] for f in failed] == [{"reason": "The file of daily audit marks is damaged"}]
    assert file.read_text() == "{ damaged"  # kept, so that a person can look at it
    assert kit.client.get("/api/audit/verify").json()["ok"] is False


def test_daily_work_that_failed_is_tried_again_later_not_every_time(kit, monkeypatch):
    file, now = damage(kit)
    done = []
    monkeypatch.setattr(kit.scheduler, "_background", lambda work, *args: (done.append(work), work(*args)))
    kit.scheduler._maintained = kit.scheduler._maintain_next = None
    kit.scheduler.tick(now)
    kit.scheduler.tick(now + timedelta(seconds=15))
    assert len(done) == 1
    kit.scheduler._maintained = kit.scheduler._unmarked = (now + timedelta(minutes=11)).date()
    kit.scheduler.tick(now + timedelta(minutes=11))
    assert (
        len(done) == 2 and len(kit.events("audit.mark_failed")) == 1 and len(kit.events("data.cleaned")) == 1
    )
    file.unlink()
    later = now + timedelta(minutes=22)
    kit.scheduler._maintained = kit.scheduler._unmarked = later.date()
    kit.scheduler.tick(later)
    assert kit.scheduler._unmarked is None
    kit.scheduler._maintained = (now + timedelta(minutes=33)).date()
    kit.scheduler.tick(now + timedelta(minutes=33))
    assert len(done) == 3


def test_failed_clean_up_is_tried_again(kit, monkeypatch):
    now, tries = datetime.now(UTC), []

    def broken(_conn, _until):
        tries.append(1)
        raise RuntimeError("no")

    monkeypatch.setattr(app.trends, "rollup", broken)
    monkeypatch.setattr(kit.state.scheduler, "_maintained", None)
    monkeypatch.setattr(kit.state.scheduler, "_maintain_next", None)

    def run_now(work, *args):
        with pytest.raises(RuntimeError):
            work(*args)

    monkeypatch.setattr(kit.state.scheduler, "_background", run_now)
    kit.state.scheduler.tick(now)
    kit.state.scheduler.tick(now + timedelta(minutes=11))
    assert len(tries) == 2


# The connection test -----------------------------------------------------------------------------
def test_a_blocked_windows_account_does_not_hide_the_other_answers(kit):
    site = kit.site(tcp_targets=[{"host": "127.0.0.1", "port": 1}])
    kit.sql("INSERT INTO logon_refusals (account) SELECT 'svc' FROM generate_series(1, 2)")
    answer = kit.client.post(f"/api/sites/{site}/test", json={"windows": ACCOUNT})
    assert answer.status_code == 200, answer.text
    found = {(row["target"], row["how"]): row["message"] for row in answer.json()}
    assert found["127.0.0.1:1", "TCP"] == "The connection was not accepted"
    windows = [message for (_, how), message in found.items() if how != "TCP"]
    assert windows and all("not tried again until" in message for message in windows)
    assert kit.remote.calls == []


def test_a_blocked_cloud_account_does_not_hide_the_other_answers(kit, monkeypatch):
    class CloudClient:
        def __init__(self, site, credential, **_):
            pass

        def sign_in(self):
            raise refused()

    replace_module(monkeypatch, app.connect, "cloud", CloudClient=CloudClient)
    site = kit.site("cloud", cloud_customer_id="abc", cloud_connectors=["cc1"])
    kit.sql("INSERT INTO logon_refusals (account) VALUES ('id-1'), ('id-1')")
    body = {"windows": ACCOUNT, "cloud": {"client_id": "id-1", "client_secret": PASSWORD}}
    answer = kit.client.post(f"/api/sites/{site}/test", json=body)
    assert answer.status_code == 200, answer.text
    said = str(answer.json())
    assert "refused too often" in said and "cc1" in said


# Messages on the Settings page ---------------------------------------------------------------------
@pytest.mark.parametrize(
    ("body", "start_of_message"),
    [
        (
            {"mail": {"to": ["ops team at example"]}},
            "Recipients: ops team at example is not a plain e-mail address",
        ),
        ({"mail": {"from": "nobody"}}, "Sender: nobody"),
        ({"mail": {"port": 0}}, "Mail server port:"),
        ({"syslog": {"port": 0}}, "Syslog server port:"),
        ({"report": {"logo_png_base64": "eA=="}}, "Logo:"),
        ({"retention": {"raw_days": 0}}, "Single readings, in days:"),
    ],
)
def test_messages_use_the_names_on_the_page(kit, body, start_of_message):
    answer = kit.client.put("/api/settings", json=body)
    assert answer.status_code == 400 and answer.json()["message"].startswith(start_of_message), answer.text


def test_every_setting_has_a_name_for_people():
    from app import sites

    wanted = {(group, name) for group, checks in sites.SETTING_CHECKS.items() for name in checks}
    assert set(sites.SETTING_NAMES) == wanted
