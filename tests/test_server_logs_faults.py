"""The log when something is wrong: a full disk, a damaged file, no database, texts that try to hide."""

from __future__ import annotations

import csv
import io
import logging
import os
import socket
import sqlite3
import threading
import time

import psycopg
import pytest
from psycopg_pool import PoolTimeout
from test_profiles_smb import share
from test_server_kit import ACCOUNT, kit  # noqa: F401
from test_server_logs import CANARY, container, entry, fill, messages, on_disk, shown, store  # noqa: F401

from app import audit, logs, sites
from app.db import log_changes
from app.logs import FILE, NOT_READ, Entry, Filter, LogStore, Unavailable, fault, mask
from app.main import _log_to_container, _query_names
from app.models import RemoteError, network_fault

# ruff: noqa: F811

DAY = 24 * 3600


def old_file(folder, days, name="damaged-20260101-000000-logs.sqlite3"):
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / name
    file.write_text(CANARY)
    then = time.time() - days * DAY
    os.utime(file, (then, then))
    return file


def reopened(folder):
    made = LogStore(folder)
    made.start()
    return made


def looked_after(store, **limits):
    """After the limits took effect: the first flush may be in the queue before the clean-up."""
    store.configure(**{"verbose": True, "keep_days": 14, "max_mb": 200} | limits)
    store.flush()
    store.flush()


# What is written -----------------------------------------------------------------------
def test_a_text_that_a_library_put_together_is_left_out(kit, container):
    logging.getLogger("pypsrp.serializer").warning(f"Failed to parse data '{CANARY}' as XML")
    logging.getLogger("pypsrp.powershell").warning("Cannot run host call, args: %s" % CANARY)  # noqa: UP031
    rows = shown(kit, area="library")["rows"]
    assert len(rows) == 2 and all(r["message"].endswith("message left out") for r in rows)
    assert "pypsrp.serializer" in str(rows) and "line" in rows[0]["message"]
    assert CANARY not in str(rows) and CANARY not in container.getvalue()
    assert "message left out" in container.getvalue()


def test_a_library_names_no_folder_in_a_share_and_no_query(kit, container):
    text = "Ignoring DFS referral for '%s' as the server returned '%s'"
    logging.getLogger("smbclient._pool").warning(text, rf"\fs1\profiles\{CANARY} x\y", rf"\\fs2\new\{CANARY}")
    logging.getLogger("urllib3.connectionpool").warning("Retrying: %s", f"/odata/Users?$filter={CANARY}")
    rows = shown(kit, area="library")["rows"]
    assert rows[1]["message"] == (
        r"Ignoring DFS referral for '\fs1\profiles\...' as the server returned '\\fs2\new\...'"
    )
    assert rows[0]["message"] == "Retrying: /odata/Users?..."
    assert CANARY not in container.getvalue()


def test_the_web_server_prints_no_query():
    log, out = logging.getLogger("uvicorn.access"), io.StringIO()
    handler, level = logging.StreamHandler(out), log.level
    _log_to_container()
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    try:
        log.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:5", "GET", f"/api/logs?q={CANARY}", "1.1", 200)
    finally:
        log.removeHandler(handler)
        log.setLevel(level)
    assert out.getvalue() == '127.0.0.1:5 - "GET /api/logs?... HTTP/1.1" 200\n'


def test_the_container_log_has_one_line_for_each_entry(kit, container):
    log = logging.getLogger("citrix_health.runs")
    log.warning("one\r\n2026 ERROR forged \x1b[2J\x85\u2028\u202e\x7f end")
    try:
        raise ValueError(CANARY)
    except ValueError:
        log.exception("It broke")
    first, second = container.getvalue().splitlines()
    assert first == r"one\r\n2026 ERROR forged \x1b[2J\x85\u2028\u202e\x7f end"
    assert second.startswith("It broke | ValueError at") and CANARY not in second


@pytest.mark.parametrize(
    "text",
    [
        "postgresql://u:p@ss-Zq7-Canary-Wx9@db/x",
        "://u:pw/Zq7-Canary-Wx9@db",
        "password: my long Zq7-Canary-Wx9",
        "password=a, b; Zq7-Canary-Wx9 host=db",
    ],
)
def test_a_password_with_odd_signs_is_hidden_whole(text):
    assert CANARY not in mask(text) and "[hidden]" in mask(text)


def test_what_follows_a_password_stays():
    assert mask("host=db password=a b c port=5432") == "host=db password=[hidden] port=5432"


def test_only_plain_names_of_a_query_are_logged(kit):
    assert _query_names("q=a&site_id=1&canary&Zq7=1&=x&&q=b") == ["other", "q", "site_id"]
    kit.client.get(f"/api/sites?{CANARY}&limit=1")
    row = shown(kit, q="/api/sites")["rows"][0]
    assert row["detail"]["query"] == ["limit", "other"]


def test_a_refusal_says_why_but_not_what_was_entered(kit):
    config = {"controllers": ["ddc1"], "monitor_url": f"ftp://{CANARY}"}
    answer = kit.client.post("/api/sites", json={"name": "x", "kind": "onprem", "config": config})
    assert answer.status_code == 400
    mail = {"smtp": {"to": [CANARY]}}
    kit.client.put("/api/settings", json=mail)
    rows = shown(kit, area="web")["rows"]
    assert any("enter an address that starts with" in r["message"] for r in rows)
    assert CANARY not in str(rows)


def test_an_address_that_is_refused_is_not_logged():
    with pytest.raises(sites.Invalid) as found:
        sites._address("Sender", CANARY)
    assert CANARY in str(found.value) and CANARY not in found.value.logged


def test_the_icon_of_the_browser_is_not_logged(kit):
    kit.client.get("/favicon.ico")
    assert "favicon" not in str(shown(kit)["rows"])


def test_a_fault_names_the_address_of_the_request(kit, monkeypatch):
    def boom(_conn):
        raise RuntimeError(CANARY)

    monkeypatch.setattr("app.routes.core._settings", boom)
    kit.client.get("/api/settings")
    row = shown(kit, level="error")["rows"][0]
    assert row["message"] == "GET /api/settings failed: RuntimeError"
    assert (row["detail"]["method"], row["detail"]["path"]) == ("GET", "/api/settings")
    assert "boom" in row["detail"]["fault"]


def test_an_audit_entry_is_not_called_done_before_it_is(kit, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(psycopg.Error), kit.state.db.connection() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        audit.record(conn, "site.created", client="x", detail={})
    assert "site.created" not in caplog.text


def test_changes_of_the_database_are_in_the_log_once(kit):
    rows = shown(kit, area="database")["rows"]
    changed = [r for r in rows if r["message"].startswith("The database was changed by 001")]
    assert len(changed) == 1 and changed[0]["detail"]["applied"]
    with kit.state.db.connection() as conn:
        logs_before = shown(kit, area="database")["total"]
        log_changes(conn)
    rows = shown(kit, area="database")["rows"]
    assert len(rows) == logs_before + 1 and rows[0]["message"].startswith("The newest change")


# Without the database ----------------------------------------------------------------------
def away(*_, **__):
    raise PoolTimeout("no database")


def test_one_plain_entry_for_each_request_without_the_database(kit, monkeypatch):
    monkeypatch.setattr(kit.state.db, "connection", away)
    before = shown(kit)["upto"]
    assert kit.client.get("/api/sites").status_code == 503
    assert kit.client.post("/api/sites", json={"name": "x", "kind": "demo", "config": {}}).status_code == 503
    rows = [r for r in shown(kit)["rows"] if r["id"] > before]
    assert [r["message"] for r in rows] == [
        "POST /api/sites: The database is not available",
        "GET /api/sites: The database is not available",
    ]
    assert "away" in rows[0]["detail"]["fault"]


def test_the_log_can_be_downloaded_without_the_database(kit, monkeypatch):
    monkeypatch.setattr(kit.state.db, "connection", away)
    answer = kit.client.get("/api/logs.txt", params={"q": "private-word"})
    assert answer.status_code == 200
    found = shown(kit, q="audit trail could not be written")["rows"]
    assert len(found) == 1 and "private-word" not in str(found)


def test_a_library_that_repeats_itself_gets_one_entry_and_a_count(kit, monkeypatch):
    pool = logging.getLogger("psycopg.pool")
    for i in range(5):
        pool.warning("error connecting in %r: %s", "pool-1", psycopg.OperationalError(f"{CANARY} {i}"))
        pool.warning("discarding broken connection: %s", f"<Connection at 0x7f{i}a>")
    assert shown(kit, area="library")["total"] == 2
    monkeypatch.setattr(logs, "REPEAT_SECONDS", 0.0)
    kit.state.logs.flush()
    rows = shown(kit, area="library")["rows"]
    counted = [r for r in rows if r["detail"].get("times") == 4]
    assert len(rows) == 4 and len(counted) == 2 and CANARY not in str(rows)
    assert "error connecting in 'pool-1': OperationalError" in str(rows)


# Limits ------------------------------------------------------------------------------------
def test_nothing_is_deleted_before_the_saved_limits_are_known(tmp_path):
    folder = tmp_path / "logs"
    first = reopened(folder)
    fill(first, entry("a month old", age=30 * DAY), entry("too old", age=100 * DAY))
    first.close()
    second = reopened(folder)
    try:
        second.flush()
        second.flush()
        assert len(messages(second)) == 2
        looked_after(second, keep_days=90)
        assert messages(second) == ["a month old"]
    finally:
        second.close()


def test_a_damaged_file_goes_when_it_is_too_old_or_too_much(store):
    fresh = old_file(store.folder, 2)
    assert store.page(Filter())["stored"]["bytes"] >= len(CANARY)
    looked_after(store, keep_days=3)
    assert fresh.exists()
    looked_after(store, keep_days=1)
    assert not fresh.exists()
    big = store.folder / "damaged-20260102-000000-logs.sqlite3"
    big.write_bytes(b"x" * 11 * 1024 * 1024)
    looked_after(store, max_mb=10)
    assert not big.exists() and store.page(Filter())["stored"]["ok"]


def fill_disk(store):
    """The file cannot grow any more."""

    def limit():
        store._db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        pages = store._db.execute("PRAGMA page_count").fetchone()[0]
        store._db.execute(f"PRAGMA max_page_count = {pages}").fetchall()

    store._ask(limit)


def full_error():
    err = sqlite3.OperationalError("database or disk is full")
    err.sqlite_errorname = "SQLITE_FULL"
    return err


def test_a_full_disk_is_cleaned_up_in_small_parts(store, monkeypatch):
    fill(store, *(entry(f"old {i}", age=30 * DAY) for i in range(120)), entry("new"))

    def full(_db):
        raise full_error()

    monkeypatch.setattr(store, "_tidy", full)
    looked_after(store)
    assert messages(store) == ["new"] and store.page(Filter())["stored"]["ok"]


def test_a_disk_without_any_room_gets_a_new_log(store, monkeypatch):
    fill(store, *(entry(f"old {i}", age=30 * DAY) for i in range(10)))
    before = store.last()[0]

    def full(_db):
        raise full_error()

    monkeypatch.setattr(store, "_tidy", full)
    monkeypatch.setattr(store, "_care_for_damaged", lambda _used: None)
    monkeypatch.setattr(logs, "_used", iter_used(full))
    looked_after(store)
    assert [m[:17] for m in messages(store)] == ["The disk was full"]
    assert store.last()[0] > before


def iter_used(full):
    """Works for the first look and then finds no room."""
    calls = []

    def used(db):
        calls.append(1)
        return 0 if len(calls) == 1 else full(db)

    return used


# Clearing -------------------------------------------------------------------------------------
def test_clearing_deletes_the_files_and_the_numbers_go_on(store):
    fill(store, *(entry(f"{CANARY} {i}") for i in range(50)))
    old_file(store.folder, 0)
    upto = store.last()[0]
    fill(store, entry("came later"))
    store.clear(upto)
    assert messages(store) == ["came later"] and store.last() == (upto + 1, 1)
    assert CANARY.encode() not in on_disk(store.folder)
    store.clear(upto + 1)
    fill(store, entry("next"))
    assert store.last() == (upto + 2, 1)
    store.clear(upto + 2)
    store.clear(store.last()[0])  # empty by now
    fill(store, entry("much later"))
    assert store.last() == (upto + 3, 1)


def test_clearing_works_when_the_disk_is_full(store):
    fill(store, *(entry("x" * 3000 + str(i)) for i in range(200)))
    fill_disk(store)
    store.add(entry("y" * 5000))
    store.flush()
    assert "the disk is full" in store.page(Filter())["stored"]["problem"]
    store.clear(store.last()[0])
    fill(store, entry("room again"))
    page = store.page(Filter(q="room"))
    assert page["stored"]["ok"] and page["total"] == 1


def test_work_that_nobody_waits_for_any_more_is_not_done(store):
    fill(store, entry("stays"))
    go, waiting = threading.Event(), threading.Event()

    def block():
        waiting.set()
        go.wait(10)

    helper = threading.Thread(target=store._ask, args=(block,))
    helper.start()
    waiting.wait(5)
    done = []
    with pytest.raises(Unavailable, match="busy"):
        store._ask(lambda: done.append(1), 0.05)
    go.set()
    helper.join(5)
    store.flush()
    assert done == [] and messages(store) == ["stays"]


def test_work_that_has_begun_is_waited_for(store):
    assert store._ask(lambda: time.sleep(0.3) or "done", 0.05) == "done"


def test_the_audit_trail_is_saved_before_the_log_is_cleared(kit, monkeypatch):
    seen = []
    clear = kit.state.logs.clear

    def spy(upto):
        seen.append(len(kit.events("logs.cleared")))  # another connection sees only what is saved
        with kit.state.db.connection() as conn:
            # This would wait for ever if the lock of the audit trail were still held
            audit.record(conn, "settings.changed", client="x", detail={})
        clear(upto)

    monkeypatch.setattr(kit.state.logs, "clear", spy)
    assert kit.client.delete("/api/logs").status_code == 200
    assert seen == [1]


# Reading ----------------------------------------------------------------------------------------
def test_a_download_goes_on_while_the_log_is_cleared(store):
    fill(store, *(entry(f"row {i:04}") for i in range(1200)))
    rows = store.every(Filter(), "message", False)
    first = next(rows)
    store.clear(store.last()[0])
    assert [first["message"], *(r["message"] for r in rows)] == [f"row {i:04}" for i in range(1200)]


@pytest.mark.parametrize("sort", list(logs.SORTS))
def test_only_the_numbers_are_sorted(store, sort):
    """Whole rows would need as much room as the log itself."""
    asked = []
    db = sqlite3.connect(":memory:")
    db.executescript(logs._SCHEMA)
    db.set_trace_callback(asked.append)
    store._select(db, Filter(), sort, True)
    db.close()
    assert len(asked) == 1 and asked[0].startswith("SELECT id FROM entries")


def test_a_download_that_cannot_be_read_says_so_at_once(kit, monkeypatch):
    def full(*_):
        raise full_error()

    kit.state.logs.flush()
    monkeypatch.setattr(kit.state.logs, "_select", full)
    answer = kit.client.get("/api/logs.csv")
    assert answer.status_code == 503
    assert answer.json()["message"] == f"{NOT_READ}: there is no room to sort so many"


def test_the_text_file_shows_signs_that_hide(kit):
    log = logging.getLogger("citrix_health.runs")
    logs.note(log, logging.INFO, "marked \x1b[2J\u202e\u200b\nforged", other="\u202e\x9b")
    kit.state.logs.flush()
    text = kit.client.get("/api/logs.txt", params={"q": "marked"}).content.decode("utf-8-sig")
    assert len(text.splitlines()) == 1 and text[:-1].isprintable()
    assert r"marked \x1b[2J\u202e\u200b\nforged" in text
    table = kit.client.get("/api/logs.csv", params={"q": "marked"}).content.decode("utf-8-sig")
    assert len(list(csv.DictReader(io.StringIO(table)))) == 1


def test_damage_that_a_reader_finds_is_repaired(store):
    fill(store, *(entry("x" * 500 + str(i)) for i in range(400)))
    store._ask(lambda: store._db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall())
    file = store.folder / FILE
    size = file.stat().st_size
    with file.open("r+b") as raw:
        raw.seek(size // 2)
        raw.write(b"\xff" * (size // 4))
    with pytest.raises(Unavailable, match="cannot be read: the log file is damaged"):
        list(store.every(Filter(q="nothing")))
    store.flush()
    fill(store, entry("goes on"))
    assert "goes on" in messages(store) and store.page(Filter())["stored"]["ok"]
    assert list(store.folder.glob("damaged-*"))


# Connection test ----------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("cause", "kind"),
    [
        (socket.gaierror(-2, "x"), "name"),
        (ConnectionRefusedError(), "refused"),
        (TimeoutError(), "timeout"),
        (OSError(), None),
    ],
)
def test_the_reason_of_a_failed_connection_is_found(cause, kind):
    outer = RuntimeError("wrapped")
    outer.__cause__ = cause
    assert network_fault(outer) == kind


def test_a_name_that_does_not_exist_is_told_apart(kit):
    host = "no-such-host.invalid"
    site = kit.site(
        tcp_targets=[{"host": host, "port": 1}, {"host": "127.0.0.1", "port": 1}],
        monitor_url=f"https://{host}",
    )
    answer = kit.client.post(f"/api/sites/{site}/test", json={"windows": ACCOUNT})
    found = {row["target"]: row["message"] for row in answer.json()}
    assert found[f"{host}:1"] == "The server name could not be found"
    assert [m for t, m in found.items() if t.startswith("https")] == ["The server name could not be found"]
    errors = {r["detail"]["target"]: r["detail"].get("error") for r in shown(kit, area="probe")["rows"]}
    assert (errors[f"{host}:1"], errors["127.0.0.1:1"]) == ("name", "refused")


def test_a_file_server_name_that_does_not_exist_is_told_apart():
    with pytest.raises(RemoteError, match="The server name could not be found"):
        list(share().scan(r"\\no-such-host.invalid\profiles"))


def test_a_check_that_does_not_apply_is_no_warning(kit):
    kit.catalog.collect["one"] = lambda ctx: ctx.observe("T-99", "x", 1)
    kit.run(kit.site())
    rows = shown(kit, q="does not apply")["rows"]
    assert [r["level"] for r in rows] == ["debug"]


def test_a_place_is_a_detail_and_not_a_message():
    try:
        raise ValueError(CANARY)
    except ValueError as err:
        record = logging.LogRecord("citrix_health", 30, "f", 1, "Failed: %s", (fault(err),), None)
    text, places = logs._message(record)
    assert text == "Failed: ValueError" and "ValueError at" in places[0]
    assert isinstance(entry("x"), Entry)
