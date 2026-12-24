"""Request checks, headers, error answers, sites, accounts, settings and the audit pages."""

import base64
import json
import logging

import psycopg
import pytest
from test_server_kit import ACCOUNT, PASSWORD, gone, kit, refused  # noqa: F401

from app import audit
from app.routes.core import csv_cell

# ruff: noqa: F811


@pytest.mark.parametrize(
    "headers",
    [
        {"Host": "evil.example"},
        {"Host": "127.0.0.1.evil.example:8090"},
        {"Origin": "http://evil.example"},
        {"Origin": "null"},
        {"Origin": "http://127.0.0.1:9999"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
    ],
)
def test_foreign_requests_are_refused_and_audited(kit, headers):
    answer = kit.client.get("/api/sites", headers=headers)
    assert answer.status_code == 403
    assert set(answer.json()) == {"message"}
    assert "Content-Security-Policy" in answer.headers
    assert len(kit.events("request.refused")) == 1


def test_changing_request_needs_the_header(kit):
    body = {"name": "x", "kind": "onprem"}
    for value in ("", "XMLHttpRequest"):
        answer = kit.client.post("/api/sites", json=body, headers={"X-Requested-With": value})
        assert answer.status_code == 403
    assert kit.sql("SELECT * FROM sites") == []
    same = {"Origin": "http://127.0.0.1:8090", "Sec-Fetch-Site": "same-origin"}
    assert kit.client.post("/api/sites", json=body, headers=same).status_code == 201


def test_large_body_is_refused(kit):
    assert kit.client.post("/api/sites", content=b"x" * 3_000_000).status_code == 413


def test_security_headers(kit):
    for path in ("/api/sites", "/healthz", "/nothing"):
        headers = kit.client.get(path).headers
        policy = headers["Content-Security-Policy"]
        assert (
            "default-src 'none'" in policy and "unsafe" not in policy and "frame-ancestors 'none'" in policy
        )
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Referrer-Policy"] == "no-referrer"
    assert kit.client.get("/api/sites").headers["Cache-Control"] == "no-store"
    assert kit.client.get("/openapi.json").status_code == 404
    assert kit.client.get("/docs").status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"site_id": 1, "packs": ["one"], "windows": {"username": "CORP\\svc", "password": [PASSWORD]}},
        {"site_id": 1, "packs": ["one"], "windows": {"username": "CORP\\svc", PASSWORD: "x"}},
        {"site_id": PASSWORD, "packs": ["one"]},
        {"site_id": 1, "packs": PASSWORD},
        {"site_id": 1, "packs": ["one"], "windows": {"username": PASSWORD, "password": PASSWORD}},
        {"site_id": 1, "packs": ["one"], "windows": {"username": "a\\b", "password": PASSWORD * 100}},
    ],
)
def test_validation_errors_do_not_echo_the_input(kit, body, caplog):
    caplog.set_level(logging.DEBUG)
    answer = kit.client.post("/api/runs", json=body)
    assert answer.status_code in (400, 422)
    assert set(answer.json()) == {"message"}
    assert PASSWORD not in answer.text and PASSWORD not in caplog.text
    assert PASSWORD not in json.dumps(kit.sql("SELECT * FROM audit"), default=str)


def test_broken_json_is_not_echoed(kit):
    answer = kit.client.post(
        "/api/runs", content=f'{{"password": "{PASSWORD}"', headers={"Content-Type": "application/json"}
    )
    assert answer.status_code == 422 and PASSWORD not in answer.text


def test_unexpected_fault_hides_its_message(kit, monkeypatch, caplog):
    def boom(_conn):
        raise RuntimeError(PASSWORD)

    monkeypatch.setattr("app.routes.core._settings", boom)
    answer = kit.client.get("/api/settings")
    assert answer.status_code == 500 and set(answer.json()) == {"message"}
    assert PASSWORD not in answer.text and PASSWORD not in caplog.text
    assert "GET /api/settings failed: RuntimeError" in caplog.text
    places = [r.log_detail.get("fault") for r in caplog.records if r.levelno == logging.ERROR]
    assert len(places) == 1 and "boom" in places[0]


def test_action_is_refused_when_its_audit_entry_cannot_be_written(kit):
    site = kit.site()
    kit.sql("REVOKE INSERT ON audit FROM citrix_health_app")
    assert kit.client.post("/api/sites", json={"name": "b", "kind": "onprem"}).status_code == 500
    assert kit.client.delete(f"/api/sites/{site}").status_code == 500
    run = kit.client.post("/api/runs", json={"site_id": site, "packs": ["one"], "windows": ACCOUNT})
    assert run.status_code == 500
    assert kit.client.get("/api/audit.csv").status_code == 500
    assert kit.remote.calls == []
    assert [r["name"] for r in kit.sql("SELECT name FROM sites")] == ["Main"]
    assert kit.sql("SELECT * FROM runs") == []


def test_every_changing_request_is_audited_with_the_stated_operator(kit):
    site = kit.site()
    headers = {"X-Operator": "Zo%C3%AB%0Afake"}
    body = {"name": "New", "kind": "onprem", "config": {"controllers": ["ddc9"]}}
    assert kit.client.put(f"/api/sites/{site}", json=body, headers=headers).status_code == 200
    entry = kit.events("site.changed")[0]
    assert entry["operator"] == "Zoëfake"
    changed = {c["setting"]: c["new"] for c in entry["detail"]["settings"]}
    assert changed == {"controllers": ["ddc9"]}
    assert kit.client.delete("/api/schedules/999").status_code == 404
    assert kit.events("request.failed")[0]["detail"]["status"] == 404


@pytest.mark.parametrize(
    "config",
    [
        {"controllers": ["ddc1; calc"]},
        {"controllers": "ddc1"},
        {"profile_shares": [{"path": "\\\\srv\\share\\..\\c$", "engine": "auto"}]},
        {"profile_shares": [{"path": "C:\\profiles", "engine": "auto"}]},
        {"monitor_url": "http://user:pw@ddc1/x"},
        {"monitor_url": "file:///etc/passwd"},
        {"monitor_url": "https://ddc1/Director"},
        {"ping_targets": ["gw; calc"]},
        {"tcp_targets": [{"host": "gw", "port": 0}]},
        {"winrm_transport": "ftp"},
        {"verify_tls": "no"},
        {"timezone": "Mars/Base"},
        {"timezone": "../../etc/passwd"},
        {"shift_windows": ["6-7"]},
        {"max_machines": True},
        {"surprise": 1},
    ],
)
def test_bad_site_settings_are_refused(kit, config):
    answer = kit.client.post("/api/sites", json={"name": "x", "kind": "onprem", "config": config})
    assert answer.status_code == 400, answer.text


def test_limits_must_belong_to_a_check_and_have_its_type(kit):
    for bad in ({"nope": 1}, {"t_warn": "high"}, {"t_warn": True}):
        body = {"name": "x", "kind": "onprem", "thresholds": bad}
        assert kit.client.post("/api/sites", json=body).status_code == 400
    site = kit.site(thresholds={"t_warn": 3})
    assert kit.client.get(f"/api/sites/{site}").json()["thresholds"] == {"t_warn": 3}


def test_site_answers_hold_every_setting_and_names_are_unique(kit):
    site = kit.site()
    found = kit.client.get(f"/api/sites/{site}").json()
    assert found["config"]["winrm_transport"] == "http" and found["config"]["max_machines"] == 5000
    assert kit.client.post("/api/sites", json={"name": "Main", "kind": "onprem"}).status_code == 400
    assert kit.client.get("/api/sites/999").status_code == 404
    kinds = kit.client.put(f"/api/sites/{site}", json={"name": "Main", "kind": "cloud"})
    assert kinds.status_code == 400


def test_sample_data_site_gets_trends(kit):
    kit.site("demo")
    assert kit.sent == ["seed"]


def save(kit, site, name="CORP\\svc", secret=PASSWORD):
    return kit.client.put(f"/api/sites/{site}/accounts/windows", json={"username": name, "secret": secret})


def test_saved_account_is_hidden_encrypted_and_tied_to_its_targets(kit):
    site = kit.site()
    answer = save(kit, site)
    assert answer.json()[0]["state"] == "ready" and PASSWORD not in answer.text
    assert PASSWORD.encode() not in bytes(kit.sql("SELECT secret FROM accounts")[0]["secret"])
    dump = json.dumps(kit.sql("SELECT * FROM audit"), default=str)
    assert PASSWORD not in dump and "account.saved" in dump

    def state(**config):
        body = {"name": "Main", "kind": "onprem", "config": config}
        return kit.client.put(f"/api/sites/{site}", json=body).json()["accounts"][0]["state"]

    assert state(controllers=["DDC1", "ddc2"], watched_processes=["a"]) == "ready"
    assert state(controllers=["evil"]) == "needs_password"
    run = {"site_id": site, "packs": ["one"], "windows": {"saved": True}}
    refused_run = kit.client.post("/api/runs", json=run)
    assert refused_run.status_code == 409 and "again" in refused_run.json()["message"]
    assert kit.remote.calls == []
    assert state(controllers=["ddc1", "ddc2"], verify_tls=False) == "needs_password"


def test_account_moved_to_another_row_cannot_be_read(kit):
    one, two = kit.site(), kit.site(name="Other", controllers=["evil"])
    save(kit, one)
    save(kit, two, secret="other")
    kit.sql("UPDATE accounts SET secret = (SELECT secret FROM accounts WHERE site_id = %s)", one)
    run = {"site_id": two, "packs": ["one"], "windows": {"saved": True}}
    assert kit.client.post("/api/runs", json=run).status_code == 409
    assert kit.remote.calls == []


def test_account_rules(kit):
    site = kit.site()
    assert save(kit, site, name="svc").status_code == 400
    cloud = kit.client.put(f"/api/sites/{site}/accounts/cloud", json={"username": "a", "secret": "b"})
    assert cloud.status_code == 400
    save(kit, site)
    assert kit.client.delete(f"/api/sites/{site}/accounts/windows").status_code == 204
    assert kit.client.delete(f"/api/sites/{site}/accounts/windows").status_code == 404
    assert kit.client.get(f"/api/sites/{site}/accounts").json() == []


def test_connection_test_tries_every_target_after_one_proof(kit):
    site = kit.site(license_server="lic1")
    kit.remote.answers["ddc2"] = gone()
    found = kit.client.post(f"/api/sites/{site}/test", json={"windows": ACCOUNT}).json()
    assert {f["target"]: f["ok"] for f in found} == {"ddc1": True, "ddc2": False, "lic1": True}


def test_connection_test_with_wrong_password_is_one_logon(kit):
    site = kit.site(license_server="lic1")
    kit.remote.answers = dict.fromkeys(("ddc1", "ddc2", "lic1"), refused())
    found = kit.client.post(f"/api/sites/{site}/test", json={"windows": ACCOUNT}).json()
    assert len(kit.remote.calls) == 1 and not any(f["ok"] for f in found)
    assert "Not tried" in found[1]["message"]


def test_connection_test_reports_each_server_that_is_gone(kit):
    site = kit.site()
    kit.remote.answers = {"ddc1": gone(), "ddc2": gone()}
    found = kit.client.post(f"/api/sites/{site}/test", json={"windows": ACCOUNT}).json()
    assert [f["message"] for f in found] == ["The server name could not be found"] * 2


def test_settings_change_only_what_is_sent(kit):
    answer = kit.client.put("/api/settings", json={"retention": {"raw_days": 10}})
    assert answer.json()["retention"] == {"raw_days": 10, "hourly_months": 13, "run_months": 13}
    assert kit.client.get("/api/settings").json()["logon_limit"] == {"tries": 2, "minutes": 60}
    changed = kit.events("settings.changed")[0]["detail"]
    assert changed == {"retention": {"raw_days": {"old": 30, "new": 10}}}


@pytest.mark.parametrize(
    "body",
    [
        {"retention": {"raw_days": 0}},
        {"logon_limit": {"tries": 100}},
        {"mail": {"password": "x"}},
        {"mail": {"enabled": True}},
        {"mail": {"to": ["a@b.example\nBcc: c@d.example"]}},
        {"mail": {"tls": "none", "use_password": True}},
        {"syslog": {"enabled": True}},
        {"report": {"logo_png_base64": base64.b64encode(b"<svg>").decode()}},
        {"surprise": {}},
        {"mail": 5},
    ],
)
def test_bad_settings_are_refused(kit, body):
    assert kit.client.put("/api/settings", json=body).status_code == 400
    assert kit.sql("SELECT * FROM app_settings") == []


def test_mail_password_belongs_to_its_server(kit):
    body = {"username": "mailer", "secret": PASSWORD}
    assert kit.client.put("/api/settings/mail-password", json=body).status_code == 400
    kit.client.put("/api/settings", json={"mail": {"host": "smtp1", "use_password": True}})
    answer = kit.client.put("/api/settings/mail-password", json=body)
    assert answer.json() == {"state": "ready", "username": "mailer"}
    kit.client.put("/api/settings", json={"mail": {"host": "smtp2"}})
    found = kit.client.get("/api/settings")
    assert found.json()["mail_account"]["state"] == "needs_password" and PASSWORD not in found.text
    assert kit.client.delete("/api/settings/mail-password").status_code == 204


def test_audit_pages(kit):
    kit.site(name="=1+1")
    first = kit.client.get("/api/audit?limit=2").json()
    assert first[0]["event"] == "audit.viewed" and len(first) == 2
    older = kit.client.get(f"/api/audit?before={first[-1]['id']}").json()
    assert all(e["id"] < first[-1]["id"] for e in older)
    assert {e["event"] for e in kit.client.get("/api/audit?event=site.created").json()} == {"site.created"}
    assert kit.client.get("/api/audit/verify").json()["ok"] is True
    text = kit.client.get("/api/audit.csv").text
    assert "audit.exported" in text and "site.created" in text
    kit.sql("UPDATE audit SET client = 'x' WHERE id = 1")
    assert kit.client.get("/api/audit/verify").json()["first_broken"] == 1


def test_csv_cells_cannot_be_formulas():
    assert [csv_cell(v) for v in ("=1", " +1", "@x", "-2", "\tx", "ok", None, 5)] == [
        "'=1", "' +1", "'@x", "'-2", "'\tx", "ok", "", "5",
    ]  # fmt: skip


def test_database_gone_is_said_plainly(kit, monkeypatch):
    def lost(*_a, **_k):
        raise psycopg.OperationalError("secret host detail")

    monkeypatch.setattr(audit, "record", lost)
    answer = kit.client.get("/api/audit")
    assert answer.status_code == 503 and "secret host" not in answer.text


def test_meta_lists_what_forms_need(kit):
    meta = kit.client.get("/api/meta").json()
    assert {c["name"] for c in meta["config"]} >= {"controllers", "timezone"}
    assert meta["checks"][0]["thresholds"] == {"t_warn": 10}
    site = kit.site()
    packs = {p["id"]: p for p in kit.client.get(f"/api/sites/{site}/packs").json()}
    assert set(packs) == {"one", "two"} and packs["one"]["windows_required"] is True
