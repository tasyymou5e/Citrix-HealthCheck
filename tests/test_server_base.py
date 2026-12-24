"""Settings, migration and rights, audit chain, vault."""

import json
import os
import stat
import threading
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from test_server_kit import ROLE, kit  # noqa: F401

from app import audit, db, settings
from app.models import Secret
from app.vault import Vault, VaultError


def secrets(tmp_path):
    for name, value in {
        "owner/owner_password": "owner-pw",
        "owner/hosted_password": "hosted-pw",
        "app/app_password": "app-pw",
        "keys/vault_key": "11" * 32,
        "keys/hash_key": "22" * 32,
    }.items():
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(value + "\n")
    return {"SECRETS_DIR": str(tmp_path)}


def test_settings_read_secret_files_and_do_not_show_them(tmp_path):
    env = secrets(tmp_path)
    found = settings.load_settings(env)
    assert found.vault_key == bytes.fromhex("11" * 32)
    assert conninfo_to_dict(found.database_url)["password"] == "app-pw"
    assert conninfo_to_dict(settings.database_url(env, owner=True))["password"] == "owner-pw"
    assert "app-pw" not in repr(found) and "1111" not in repr(found) and "\\x11" not in repr(found)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://u@db.example/x",
        "postgresql://u@db.example/x?sslmode=require",
        "postgresql://u:hidden-pw@db.example/x?sslmode=verify-full",
        "not a url at all",
    ],
)
def test_hosted_database_needs_verified_tls_and_no_password_in_the_address(tmp_path, url):
    env = secrets(tmp_path) | {"DATABASE_URL": url}
    with pytest.raises(settings.ConfigurationError) as err:
        settings.database_url(env)
    assert "hidden-pw" not in str(err.value)


def test_hosted_database_uses_the_app_role_for_the_app_and_the_given_user_for_migration(tmp_path):
    env = secrets(tmp_path) | {"DATABASE_URL": "postgresql://boss@db.example/x?sslmode=verify-full"}
    normal = conninfo_to_dict(settings.database_url(env))
    owner = conninfo_to_dict(settings.database_url(env, owner=True))
    assert (normal["user"], normal["sslmode"], normal["password"]) == (ROLE, "verify-full", "app-pw")
    assert (owner["user"], owner["password"]) == ("boss", "hosted-pw")


def test_damaged_key_stops_start_up(tmp_path):
    env = secrets(tmp_path)
    (tmp_path / "keys/vault_key").write_text("1234")
    with pytest.raises(settings.ConfigurationError, match="damaged"):
        settings.load_settings(env)


def test_migration_twice_is_harmless(database_url):
    db.migrate(database_url, ROLE, None)
    db.migrate(database_url, ROLE, None)
    with psycopg.connect(database_url) as conn:
        assert conn.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] >= 1


@pytest.mark.parametrize(
    "query",
    [
        "UPDATE audit SET event = 'x'",
        "DELETE FROM audit",
        "TRUNCATE audit",
        "DROP TABLE audit",
        "ALTER TABLE audit DISABLE TRIGGER ALL",
        "DELETE FROM schema_migrations",
        "CREATE TABLE mine (x int)",
    ],
)
def test_app_role_cannot_change_the_audit_trail(kit, query):  # noqa: F811
    with pytest.raises(psycopg.errors.InsufficientPrivilege), kit.state.db.connection() as conn:
        conn.execute(query)


def test_upsert_counts_only_new_rows_and_keeps_the_first(database_url):
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        conn.execute("CREATE TABLE t (k int PRIMARY KEY, v jsonb, w text)")
        assert (
            db.upsert(conn, "t", [{"k": 1, "v": {"a": float("nan")}}, {"k": 2, "w": "b\x00c"}], ("k",)) == 2
        )
        assert db.upsert(conn, "t", [{"k": 1, "w": "later"}, {"k": 3}], ("k",)) == 1
        rows = conn.execute("SELECT * FROM t ORDER BY k").fetchall()
        assert rows[0] == {"k": 1, "v": {"a": "nan"}, "w": None}
        assert rows[1]["w"] == "bc"


@pytest.fixture
def conn(database_url):
    db.migrate(database_url, ROLE, None)
    with psycopg.connect(database_url, row_factory=dict_row, autocommit=True) as found:
        yield found


def add(conn, n=3):
    for i in range(n):
        with conn.transaction():
            audit.record(conn, "test", client="c", operator="Zoë", detail={"n": i, "x": 1.10, "s": "é\x00"})


def test_untouched_chain_is_valid(conn, tmp_path):
    add(conn)
    with conn.transaction():
        found = audit.verify(conn, tmp_path)
    assert (found.ok, found.entries, found.first_broken) == (True, 3, None)


@pytest.mark.parametrize(
    ("change", "broken"),
    [
        ("UPDATE audit SET detail = '{}' WHERE id = 2", 2),
        ("UPDATE audit SET operator = 'someone' WHERE id = 1", 1),
        ("UPDATE audit SET at = at + interval '1 second' WHERE id = 3", 3),
        ("DELETE FROM audit WHERE id = 2", 2),
    ],
)
def test_changed_or_missing_entry_is_found(conn, tmp_path, change, broken):
    add(conn)
    conn.execute(change)
    with conn.transaction():
        found = audit.verify(conn, tmp_path)
    assert (found.ok, found.first_broken) == (False, broken)


def test_daily_mark_finds_a_cut_tail_and_a_rewritten_chain(conn, tmp_path):
    add(conn)
    now = datetime(2026, 1, 5, tzinfo=UTC)
    assert audit.anchor(conn, tmp_path, now) is True
    assert audit.anchor(conn, tmp_path, now + timedelta(hours=3)) is False
    conn.execute("DELETE FROM audit WHERE id = 3")
    with conn.transaction():
        assert audit.verify(conn, tmp_path).first_broken == 3
    conn.execute("DELETE FROM audit")
    add(conn, 4)  # a complete, self-consistent chain, but not the one that was marked
    with conn.transaction():
        assert audit.verify(conn, tmp_path).ok is False


def test_parallel_writers_keep_one_chain(database_url, conn, tmp_path):
    def write():
        with psycopg.connect(database_url) as own:
            for i in range(10):
                with own.transaction():
                    audit.record(own, "test", client="c", detail={"i": i})

    threads = [threading.Thread(target=write) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    with conn.transaction():
        found = audit.verify(conn, tmp_path)
    assert (found.ok, found.entries) == (True, 60)


def test_audit_refuses_secrets_and_rolls_back_with_its_action(conn):
    with pytest.raises(ValueError, match="may not hold"):
        audit.record(conn, "test", client="c", detail={"a": [{"Password": "x"}]})
    with pytest.raises(RuntimeError), conn.transaction():
        audit.record(conn, "test", client="c", detail={})
        raise RuntimeError
    assert conn.execute("SELECT count(*) AS n FROM audit").fetchone()["n"] == 0


def test_vault_round_trip_and_binding():
    vault = Vault(os.urandom(32))
    blob = vault.encrypt(Secret("pä55"), 1, "windows", "svc", "abc")
    assert vault.decrypt(blob, 1, "windows", "svc", "abc").reveal() == "pä55"
    assert "pä55".encode() not in blob
    assert blob != vault.encrypt(Secret("pä55"), 1, "windows", "svc", "abc")
    for wrong in ((2, "windows", "svc", "abc"), (1, "windows", "svc", "abd")):
        with pytest.raises(VaultError):
            vault.decrypt(blob, *wrong)
    with pytest.raises(VaultError):
        Vault(os.urandom(32)).decrypt(blob, 1, "windows", "svc", "abc")


def test_init_makes_secrets_once(tmp_path, monkeypatch):
    import importlib.util

    path = settings.Path(__file__).parent.parent / "tools" / "init.py"
    spec = importlib.util.spec_from_file_location("server_init", path)
    init = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(init)
    init.create(tmp_path, own=False)
    first = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert len(first) == 4 and len(set(first.values())) == 4
    init.create(tmp_path, own=False)
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == first
    assert all(not stat.S_IMODE(p.stat().st_mode) & 0o007 for p in first)
    found = settings.load_settings({"SECRETS_DIR": str(tmp_path)})
    assert len(found.vault_key) == 32 and json.dumps(found.allowed_hosts)


def test_own_certificate_authorities_are_added_to_the_public_ones(tmp_path, monkeypatch):
    import certifi

    for name in ("REQUESTS_CA_BUNDLE", "SSL_CERT_FILE"):
        monkeypatch.setenv(name, "before")
    env, bundle = {"CA_FOLDER": str(tmp_path / "certs")}, tmp_path / "all.pem"
    assert settings.trust_authorities(env, bundle) == 0 and os.environ["SSL_CERT_FILE"] == "before"
    (tmp_path / "certs").mkdir()
    public = settings.Path(certifi.where()).read_text("utf-8")
    end = "-----END CERTIFICATE-----"
    own = public[public.index("-----BEGIN") : public.index(end)] + end + "\n"
    (tmp_path / "certs/own.crt").write_text(own)
    assert settings.trust_authorities(env, bundle) == 1
    assert bundle.read_text("utf-8").count(end) == public.count(end) + 1
    assert os.environ["REQUESTS_CA_BUNDLE"] == str(bundle)
    (tmp_path / "certs/bad.pem").write_text("not a certificate")
    with pytest.raises(settings.ConfigurationError, match="bad.pem"):
        settings.trust_authorities(env, bundle)
