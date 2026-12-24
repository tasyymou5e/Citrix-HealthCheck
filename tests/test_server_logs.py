"""The app's own log: what is stored, what never is, and how the page reads it."""

from __future__ import annotations

import csv
import io
import logging
import sqlite3
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import get_args

import pytest
import requests
import responses
from fastapi.testclient import TestClient
from test_cloud_client import MACHINES, TOKENS
from test_cloud_client import SECRET as CLOUD_SECRET
from test_cloud_client import make as cloud_client
from test_monitor_connect import BASE
from test_monitor_connect import client as monitor_client
from test_profiles_smb import PASSWORD as SHARE_PASSWORD
from test_profiles_smb import library, share  # noqa: F401
from test_reports_notify import MailServer, certificate, mail, send, trusted  # noqa: F401
from test_server_kit import ACCOUNT, HEADERS, PASSWORD, kit, refused  # noqa: F401

from app import logs, sites
from app.connect import winrm
from app.logs import FILE, About, Entry, Filter, LogStore
from app.main import create_app
from app.models import RemoteError, Secret, Site, WindowsCredential
from app.routes import logs as route

# ruff: noqa: F811

CANARY = "Zq7-Canary-Wx9"
NOW = datetime.now(UTC).replace(microsecond=0)
SHOP, YARD = About(1, "alpha", None), About(2, "Beta", "run-2")


def entry(message="Hello", level=1, logger="citrix_health.app", about=None, ms=None, age=0, **detail):
    at = int((NOW - timedelta(seconds=age)).timestamp() * 1000)
    return Entry(at, level, logger, about or About(), message, ms, detail)


@pytest.fixture
def store(tmp_path):
    made = LogStore(tmp_path / "logs")
    made.start()
    yield made
    made.close()


def fill(store, *entries):
    for one in entries:
        store.add(one)
    store.flush()
    return store


def messages(store, wanted=None, *order):
    return [r["message"] for r in store.page(wanted or Filter(), *order)["rows"]]


def on_disk(folder):
    return b"".join(p.read_bytes() for p in folder.iterdir() if p.is_file())


def shown(kit, **query):
    kit.state.logs.flush()
    answer = kit.client.get("/api/logs", params={"limit": 500} | query)
    assert answer.status_code == 200, answer.text
    return answer.json()


# Sorting and filtering ---------------------------------------------------------
MIXED = (
    entry("banana", 3, "citrix_health.web", SHOP, 5.5, age=30),
    entry("Apple", 0, "citrix_health.smb", YARD, None, age=10),
    entry("cherry", 2, "citrix_health.app", None, 100, age=40),
    entry("date", 1, "citrix_health.runs", None, 20, age=20),
)


@pytest.mark.parametrize(
    ("sort", "rising", "falling"),
    [
        ("at", "3142", "2413"),
        ("level", "2431", "1342"),
        ("area", "3421", "1243"),
        ("site", "1234", "2143"),  # those without a site stay last both ways, ties by number
        ("message", "2134", "4312"),
        ("duration", "1432", "3412"),
    ],
)
def test_every_column_sorts_both_ways(store, sort, rising, falling):
    fill(store, *MIXED)
    first = min(r["id"] for r in store.page(Filter())["rows"]) - 1

    def order(down):
        return "".join(str(r["id"] - first) for r in store.page(Filter(), sort, down)["rows"])

    assert (order(False), order(True)) == (rising, falling)


@pytest.mark.parametrize(
    ("wanted", "found"),
    [
        (Filter(level="warning"), ["banana", "cherry"]),
        (Filter(area="smb"), ["Apple"]),
        (Filter(site_id=1), ["banana"]),
        (Filter(run_id="run-2"), ["Apple"]),
        (Filter(since=NOW - timedelta(seconds=20)), ["Apple", "date"]),
        (Filter(until=NOW - timedelta(seconds=30)), ["banana", "cherry"]),
        (Filter(q="BETA apple"), ["Apple"]),
        (Filter(q="apple banana"), []),
    ],
)
def test_filters(store, wanted, found):
    fill(store, *MIXED)
    page = store.page(wanted)
    assert sorted(r["message"] for r in page["rows"]) == sorted(found)
    assert page["total"] == len(found)


def test_counts_leave_the_level_out(store):
    page = fill(store, *MIXED).page(Filter(level="error"))
    assert page["counts"] == {"debug": 1, "info": 1, "warning": 1, "error": 1} and page["total"] == 1


def test_words_are_taken_literally_and_found_in_the_details(store):
    fill(store, entry("100% done"), entry("100 done"), entry("a_b"), entry("axb"), entry("wow!"))
    fill(store, entry("path", path='C:\\Temp\\"x"'), entry("Größe ÄRGER"))
    for word, found in {
        "100%": ["100% done"],
        "a_b": ["a_b"],
        "w!": ["wow!"],
        "C:\\Temp": ["path"],
        '"x"': ["path"],
        "ärger": ["Größe ÄRGER"],
    }.items():
        assert messages(store, Filter(q=word)) == found, word


def test_pages_stay_the_same_while_entries_arrive(store):
    fill(store, *(entry(f"n{i}", age=100 - i) for i in range(10)))
    first = store.page(Filter(), limit=4)
    fill(store, *(entry(f"new{i}") for i in range(5)))
    second = store.page(Filter(upto=first["upto"]), limit=6, offset=4)
    assert [r["message"] for r in first["rows"] + second["rows"]] == [f"n{i}" for i in range(9, -1, -1)]
    assert second["total"] == 10 and store.page(Filter())["total"] == 15


@pytest.mark.parametrize(
    "query",
    ["level=loud", "area=kitchen", "sort=id;drop", "dir=up", "limit=0", "limit=501", "since=soon"]
    + ["offset=-1", "run_id=x"],
)
def test_odd_values_are_refused_in_plain_words(kit, query):
    answer = kit.client.get(f"/api/logs?{query}")
    assert answer.status_code in (400, 422) and isinstance(answer.json()["message"], str)


def test_the_areas_match_those_of_the_address():
    assert sorted(get_args(route.Area)) == sorted(logs.AREAS)


# Storage -----------------------------------------------------------------------
def test_too_many_entries_are_dropped_and_counted(tmp_path):
    store = LogStore(tmp_path, size=5)
    start = time.monotonic()
    for i in range(12):
        store.add(entry(f"n{i}"))
    assert time.monotonic() - start < 1  # nobody waits for the log
    store.start()
    store.flush()
    page = store.page(Filter())
    store.close()
    assert page["stored"]["lost"] == 7
    assert any(r["level"] == "warning" and r["detail"] == {"lost": 7} for r in page["rows"])


def test_what_still_waits_is_written_at_the_end(tmp_path):
    store = LogStore(tmp_path)
    store.start()
    for i in range(3000):
        store.add(entry(f"n{i}"))
    store.close()
    with sqlite3.connect(tmp_path / FILE) as db:
        assert db.execute("SELECT count(*) FROM entries").fetchone()[0] == 3000


def test_a_damaged_file_is_set_aside(tmp_path):
    (tmp_path / FILE).write_bytes(b"this is no database" * 500)
    store = LogStore(tmp_path)
    store.start()
    fill(store, entry("after"))
    page = store.page(Filter())
    store.close()
    assert page["stored"]["ok"] and "after" in [r["message"] for r in page["rows"]]
    assert any("damaged" in r["message"] for r in page["rows"])
    assert len(list(tmp_path.glob("damaged-*"))) == 1


def test_a_file_damaged_while_in_use_is_set_aside(tmp_path):
    store = LogStore(tmp_path)
    store.start()
    fill(store, *(entry(f"n{i}" * 200) for i in range(500)))
    store.close()
    path = tmp_path / FILE
    whole = path.read_bytes()
    path.write_bytes(whole[:4096] + b"\xff" * (len(whole) - 4096))
    again = LogStore(tmp_path)
    again.start()
    fill(again, entry("after"))
    page = again.page(Filter())
    again.close()
    assert page["stored"]["ok"] and "after" in [r["message"] for r in page["rows"]]


def test_a_folder_that_cannot_be_used_is_said_and_harms_nobody(tmp_path):
    (tmp_path / "file").write_text("in the way")
    store = LogStore(tmp_path / "file" / "logs")
    store.start()
    fill(store, entry())
    page = store.page(Filter())
    store.close()
    assert page["rows"] == [] and page["stored"]["ok"] is False
    assert page["stored"]["problem"] == "Log entries cannot be stored: the log folder cannot be written"


def test_old_entries_go(store):
    fill(store, entry("old", age=3 * 86400), entry("young", age=86400))
    store.configure(True, 2, 200)
    store.flush()
    assert messages(store) == ["young"]


def test_a_full_log_loses_its_oldest_and_the_file_shrinks(store):
    fill(store, *(entry(f"n{i} " + "x" * 1000) for i in range(4000)))
    before = store.page(Filter())["stored"]["bytes"]
    store.configure(True, 14, 1)
    store.flush()
    page = store.page(Filter(), "at", True)
    assert before > 4_000_000 and page["stored"]["bytes"] <= 1.2 * 1024 * 1024
    assert page["rows"][0]["message"].startswith("n3999 ") and 100 < page["total"] < 1100


def test_no_handler_or_thread_stays_behind(kit):
    def now():
        handlers = [h for h in logging.getLogger().handlers if isinstance(h, logs.Collector)]
        return len(handlers), sum(t.name == "log-writer" for t in threading.enumerate())

    before = now()
    for _ in range(2):
        with TestClient(create_app(kit.settings, start_scheduler=False), base_url="http://127.0.0.1"):
            assert now() == (before[0] + 1, before[1] + 1)
    assert now() == before == (1, 1)


# What is collected -------------------------------------------------------------
def test_libraries_are_heard_only_when_something_is_wrong(kit):
    library_log = logging.getLogger("urllib3.connectionpool")
    library_log.setLevel(logging.DEBUG)
    try:
        library_log.debug("private-debug")
        library_log.info("private-info")
        library_log.warning("Retrying %s", 1)
    finally:
        library_log.setLevel(logging.NOTSET)
    rows = shown(kit, area="library")["rows"]
    assert [(r["message"], r["detail"]["logger"]) for r in rows] == [("Retrying 1", "urllib3.connectionpool")]


def test_an_exception_keeps_its_place_but_not_its_text(kit):
    try:
        raise ValueError(CANARY)
    except ValueError:
        logging.getLogger("citrix_health.runs").exception("It broke")
    found = shown(kit, q="broke")["rows"][0]
    assert found["level"] == "error" and "ValueError at" in str(found["detail"])
    assert CANARY not in str(found)


def test_requests_are_logged_without_values_and_the_viewer_is_not(kit):
    kit.client.get("/api/audit?q=private-word")
    kit.client.get("/api/logs?q=private-word")
    kit.client.get("/healthz")
    rows = shown(kit, area="web")["rows"]
    paths = {r["detail"]["path"] for r in rows if "path" in r["detail"]}
    assert "/api/audit" in paths and not paths & {"/api/logs", "/healthz"}
    assert "private-word" not in str(rows)


def test_verbose_is_switched_at_once(kit):
    log = logging.getLogger("citrix_health.runs")
    change = {"logs": {"verbose": False, "keep_days": 14, "max_mb": 200}}
    assert kit.client.put("/api/settings", json=change).status_code == 200
    log.debug("quiet one")
    log.info("loud one")
    page = shown(kit, q="one", area="runs")
    assert [r["message"] for r in page["rows"]] == ["loud one"] and page["stored"]["verbose"] is False
    change["logs"]["verbose"] = True
    assert kit.client.put("/api/settings", json=change).status_code == 200
    log.debug("quiet two")
    assert [r["message"] for r in shown(kit, q="two", area="runs")["rows"]] == ["quiet two"]


@pytest.mark.parametrize(
    "change", [{"keep_days": 0}, {"keep_days": 366}, {"max_mb": 9}, {"max_mb": 5001}, {"verbose": "x"}]
)
def test_settings_out_of_range_are_refused(kit, change):
    body = {"logs": {"verbose": True, "keep_days": 14, "max_mb": 200} | change}
    assert kit.client.put("/api/settings", json=body).status_code in (400, 422)


# Site and run -------------------------------------------------------------------
def test_two_runs_at_once_are_not_mixed(kit):
    together = threading.Barrier(2, timeout=20)
    log = logging.getLogger("citrix_health.winrm")

    def collect(ctx):
        together.wait()

        def one(n):
            time.sleep(0.005)
            log.debug("work of %s, part %s", ctx.site.name, n)

        list(ctx.map(one, range(20)))

    kit.catalog.collect["one"] = collect
    runs = {}
    for name in ("North", "South"):
        site = kit.site(name=name)
        body = {"site_id": site, "packs": ["one"], "windows": ACCOUNT}
        runs[name] = (site, kit.client.post("/api/runs", json=body).json()["id"])
    for name, (site, run) in runs.items():
        kit.wait(run)
        rows = shown(kit, run_id=run)["rows"]
        parts = [r for r in rows if r["message"].startswith("work of")]
        assert len(parts) == 20 and all(name in r["message"] for r in parts)
        assert {(r["site_id"], r["site_name"]) for r in rows} == {(site, name)}
        said = [r["message"] for r in rows]
        assert "Run queued" in said and any(m.startswith("Run finished") for m in said)


def test_a_thread_keeps_the_site_only_when_it_is_carried_over(store):
    log = logging.getLogger("citrix_health.smb")
    with logs.about(Site(7, "Seven", "onprem", {}, {})):
        for work in (logs.carry(lambda: log.debug("carried")), lambda: log.debug("not carried")):
            thread = threading.Thread(target=work)
            thread.start()
            thread.join()
    store.flush()
    found = {r["message"]: r["site_name"] for r in store.page(Filter())["rows"]}
    assert found["carried"] == "Seven" and found["not carried"] is None


# Secrets --------------------------------------------------------------------------
@pytest.mark.parametrize(
    "text",
    [
        f"password={CANARY}",
        f'{{"secret": "{CANARY}"}}',
        f"Authorization: Bearer {CANARY}",
        f"Negotiate {CANARY}",
        f"CwsAuth Bearer={CANARY}",
        f"https://svc:{CANARY}@srv1/x",
    ],
)
def test_the_last_filter_masks_what_looks_like_a_secret(store, text):
    logs.note(logging.getLogger("citrix_health.app"), logging.INFO, text, said=text, client_secret=CANARY)
    store.flush()
    assert messages(store) and CANARY.encode() not in on_disk(store.folder)


@pytest.fixture
def container():
    """The container's log. pytest has its own handlers, so the app does not add this one itself."""
    stream = logging.StreamHandler(io.StringIO())
    stream.setFormatter(logs.MaskedFormatter("%(message)s"))
    logging.getLogger().addHandler(stream)
    yield stream.stream
    logging.getLogger().removeHandler(stream)


def test_no_secret_reaches_the_file_or_the_container_log(
    kit, library, certificate, trusted, container, monkeypatch, capfd
):
    """Each secret goes through the paths that fail, where a library's own words could carry it."""
    ran = []

    def fails(call):
        with pytest.raises(RemoteError):
            call()
        ran.append(call)

    # WinRM
    def broken(*_):
        raise RuntimeError(f"cannot sign in with {CANARY}")

    monkeypatch.setattr(winrm, "RunspacePool", broken)
    account = WindowsCredential("CORP\\svc", Secret(CANARY))
    fails(lambda: winrm.WinRm(Site(1, "x", "onprem", {}, {}), account).run("srv1", "common", {"x": CANARY}))
    # SMB
    library(sign_in=ValueError(f"bad {SHARE_PASSWORD}"))
    fails(lambda: list(share().scan("\\\\fs1\\profiles")))
    # Monitor and Citrix Cloud
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        mock.get(f"{BASE}/Sessions", status=500, body=CANARY)
        mock.get(f"{BASE}/Machines", body=requests.ConnectionError(CANARY))
        fails(lambda: list(monitor_client().get("Sessions?$filter=Name eq 'private-person'")))
        fails(lambda: list(monitor_client().get("Machines")))
        mock.post(TOKENS, json={"access_token": f"t-{CANARY}", "expires_in": "3600"})
        mock.get(MACHINES, status=403, body=f"{CANARY} {CLOUD_SECRET}")
        fails(lambda: list(cloud_client().get("Machines")))
    with responses.RequestsMock() as mock:
        mock.post(TOKENS, status=400, body=f"{CANARY} {CLOUD_SECRET}")
        fails(cloud_client().sign_in)
    # Mail
    monkeypatch.setattr(sites, "mail_account", lambda conn, vault: ("app", Secret(CANARY)))
    mail(kit, MailServer(certificate, "tls", accept_login=False).port, "tls", use_password=True)
    assert not send(kit).sent
    # The web form: an account with a fault in it, a refused one, and a fault in the app itself
    site = kit.site()
    body = {"site_id": site, "packs": ["one"], "windows": {"username": 5, "password": CANARY}}
    assert kit.client.post("/api/runs", json=body).status_code >= 400
    kit.remote.answers = dict.fromkeys(("ddc1", "ddc2"), refused())
    kit.client.post("/api/runs", json=body | {"windows": ACCOUNT})
    monkeypatch.setattr(kit.state.engine, "start", broken)
    kit.remote.answers = {}
    kit.client.post("/api/runs", json=body | {"windows": ACCOUNT | {"password": CANARY}})

    kit.state.logs.flush()
    out, err = capfd.readouterr()
    said = (out + err + container.getvalue()).encode()
    file = on_disk(kit.state.logs.folder)
    assert len(ran) == 6 and b"Script common on srv1" in file and b"E-mail through" in file
    areas = {r["area"] for r in shown(kit)["rows"]}
    assert {"winrm", "smb", "monitor", "cloud", "notify", "web"} <= areas
    for secret in (CANARY, PASSWORD, SHARE_PASSWORD, CLOUD_SECRET, "private-person"):
        assert secret.encode() not in file, secret
        assert secret.encode() not in said, secret


# Download, clearing, and life without the database -----------------------------------
def test_the_download_holds_every_match_and_no_formula(kit):
    log = logging.getLogger("citrix_health.runs")
    for i in range(700):
        logs.note(log, logging.INFO, f"=1+{i} bulk")
    kit.state.logs.flush()
    query = {"q": "bulk", "sort": "message", "dir": "asc"}
    answer = kit.client.get("/api/logs.csv", params=query)
    rows = list(csv.DictReader(io.StringIO(answer.content.decode("utf-8-sig"))))
    assert len(rows) == 700 and [r["message"] for r in rows] == sorted(r["message"] for r in rows)
    assert not any(r["message"].startswith("=") for r in rows)
    text = kit.client.get("/api/logs.txt", params=query).content.decode("utf-8-sig")
    assert len(text.splitlines()) == 700 and "attachment" in answer.headers["content-disposition"]
    first, second = kit.events("logs.exported")
    assert (first["detail"]["format"], second["detail"]["format"]) == ("csv", "txt")
    assert "bulk" not in str(first["detail"])


def test_clearing_leaves_one_entry_and_an_audit_entry(kit):
    logging.getLogger("citrix_health.runs").info("to be forgotten")
    before = shown(kit)["stored"]["entries"]
    answer = kit.client.delete("/api/logs")
    assert answer.status_code == 200 and answer.json()["entries"] >= before
    rows = shown(kit)["rows"]
    assert [r["message"] for r in rows if r["level"] != "debug"] == ["The log was cleared"]
    assert b"to be forgotten" not in on_disk(kit.state.logs.folder)
    assert kit.events("logs.cleared")[0]["detail"] == answer.json()


def test_clearing_needs_the_page_header(kit):
    assert kit.client.delete("/api/logs", headers={next(iter(HEADERS)): ""}).status_code == 403


def test_the_log_is_readable_while_the_database_is_away(kit, monkeypatch):
    def away(*_, **__):
        raise ConnectionError("no database")

    monkeypatch.setattr(kit.state.db, "connection", away)
    assert kit.client.get("/api/sites").status_code >= 500
    page = shown(kit, level="warning")
    assert page["stored"]["ok"] and any("/api/sites" in r["message"] for r in page["rows"])
    assert kit.client.delete("/api/logs").status_code >= 500
    assert shown(kit)["stored"]["entries"] > 0


def test_a_log_that_cannot_be_stored_does_not_stop_the_app(kit):
    (kit.settings.log_dir.parent / "file").write_text("in the way")
    settings = replace(kit.settings, log_dir=kit.settings.log_dir.parent / "file")
    with TestClient(create_app(settings, start_scheduler=False), base_url="http://127.0.0.1") as web:
        assert web.get("/api/sites").status_code == 200
        answer = web.get("/api/logs")
        assert answer.status_code == 200 and not answer.json()["stored"]["ok"]
