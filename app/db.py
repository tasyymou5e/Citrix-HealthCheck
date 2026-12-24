"""PostgreSQL access: the pool, the migration and one safe insert helper."""

from __future__ import annotations

import logging
import math
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, LiteralString, cast

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from app.logs import fault, note

log = logging.getLogger("citrix_health.db")
MIGRATIONS = Path(__file__).resolve().parent / "migrations"
MIGRATION_LOCK = 7_203_001


class Database:
    def __init__(self, url: str) -> None:
        self._failing = False
        self._pool = ConnectionPool(
            url,
            min_size=1,
            max_size=20,
            timeout=15,
            open=True,
            check=ConnectionPool.check_connection,
            kwargs={"row_factory": dict_row, "connect_timeout": 10},
        )

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection[dict[str, Any]]]:
        """One transaction: committed on success, rolled back on any error."""
        try:
            with self._pool.connection() as conn:
                yield cast("psycopg.Connection[dict[str, Any]]", conn)
        except psycopg.OperationalError as err:  # also when no connection came in time
            # Only the first one: each request or run that fails has an entry of its own
            if not self._failing:
                self._failing = True
                log.warning("A database call failed: %s", fault(err))
            raise
        if self._failing:
            self._failing = False
            log.info("Database calls work again")

    def close(self) -> None:
        self._pool.close()


def clean(value: Any) -> Any:
    """Text and numbers PostgreSQL can store. NaN and infinity become text, so no rule reads them as good."""
    if isinstance(value, str):
        return value.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {str(clean(str(k))): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    return value


def _adapt(value: Any) -> Any:
    value = clean(value)
    return Jsonb(value) if isinstance(value, dict) else value


def upsert(
    conn: psycopg.Connection[Any], table: str, rows: list[dict[str, Any]], key: tuple[str, ...]
) -> int:
    """Insert rows, leaving any row whose key is already there. Returns how many were new."""
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(tuple(sorted(row)), []).append(row)
    new = 0
    for columns, group in groups.items():
        query = sql.SQL("INSERT INTO {} ({}) VALUES ({}) ON CONFLICT ({}) DO NOTHING").format(
            sql.Identifier(table),
            sql.SQL(", ").join(map(sql.Identifier, columns)),
            sql.SQL(", ").join(sql.Placeholder() * len(columns)),
            sql.SQL(", ").join(map(sql.Identifier, key)),
        )
        with conn.cursor() as cur:
            cur.executemany(query, [[_adapt(row[c]) for c in columns] for row in group])
            new += max(cur.rowcount, 0)
    return new


def migrate(owner_url: str, app_role: str | None, app_password: str | None) -> None:
    """Apply new migration files as the owner, then set the rights of the app role."""
    with psycopg.connect(owner_url, connect_timeout=15) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK,))
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {row[0] for row in conn.execute("SELECT name FROM schema_migrations").fetchall()}
        for path in sorted(MIGRATIONS.glob("*.sql")):
            if path.name in done:
                continue
            conn.execute(cast(LiteralString, path.read_text("utf-8")))
            conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))
            log.info("Applied %s", path.name)
        if app_role:
            _grant(conn, app_role, app_password)


def log_changes(conn: psycopg.Connection[dict[str, Any]]) -> None:
    """What the init container did to the database before this start. It has no log of its own."""
    done = conn.execute(
        "SELECT name, applied_at, applied_at > coalesce((SELECT max(at) FROM audit WHERE event = 'app.started'),"
        " '-infinity') AS new FROM schema_migrations ORDER BY name"
    ).fetchall()
    for row in done:
        if row["new"]:
            applied = row["applied_at"].isoformat(timespec="seconds")
            note(log, logging.INFO, f"The database was changed by {row['name']}", applied=applied)
    last = done[-1]["name"] if done else "none"
    note(log, logging.DEBUG, f"The newest change of the database is {last}", changes=len(done))


def _grant(conn: psycopg.Connection[Any], role: str, password: str | None) -> None:
    name = sql.Identifier(role)
    if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
        conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(name))
    if password:
        # Hashed here, so the clear password never travels in SQL or reaches a server log.
        hashed = conn.pgconn.encrypt_password(password.encode(), role.encode(), b"scram-sha-256")
        conn.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(name, sql.Literal(hashed.decode())))
    conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(name))
    conn.execute(sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {}, PUBLIC").format(name))
    conn.execute(
        sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}").format(name)
    )
    conn.execute(sql.SQL("REVOKE UPDATE, DELETE ON audit FROM {}").format(name))
    conn.execute(sql.SQL("REVOKE INSERT, UPDATE, DELETE ON schema_migrations FROM {}").format(name))


def main() -> None:
    from app import settings

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        settings.trust_authorities()
        migrate(settings.database_url(owner=True), settings.APP_ROLE, settings.app_password())
    except settings.ConfigurationError as err:
        raise SystemExit(str(err)) from None
    except psycopg.OperationalError as err:
        raise SystemExit(f"The database could not be reached or refused the owner: {err}") from None
    log.info("The database is ready")


if __name__ == "__main__":
    main()
