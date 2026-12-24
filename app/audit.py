"""Append-only, hash-chained audit trail. Each entry's hash covers the entry before it.

A database administrator could still rewrite the whole chain, so the last entry of each day is also
written to a file on another volume and to the container log. verify() compares the chain with that file.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row

from app.db import clean

log = logging.getLogger("citrix_health.audit")
AUDIT_LOCK = 7_203_002
GENESIS = "0" * 64
ANCHOR_FILE = "audit-anchors.jsonl"
SECRET_WORDS = ("password", "secret", "token")


@dataclass(frozen=True)
class Verification:
    ok: bool
    entries: int
    first_broken: int | None
    anchors: int  # daily anchors compared
    last_anchor: str | None
    message: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _refuse_secrets(value: Any) -> None:
    if isinstance(value, dict):
        for name, inner in value.items():
            named = any(word in str(name).casefold() for word in SECRET_WORDS)
            if named and inner is not None and not isinstance(inner, bool):
                raise ValueError("An audit entry may not hold a password, secret or token")
            _refuse_secrets(inner)
    elif isinstance(value, (list, tuple)):
        for inner in value:
            _refuse_secrets(inner)


def _hash(row: dict[str, Any]) -> str:
    fields = [
        row["id"],
        row["at"].astimezone(UTC).isoformat(timespec="microseconds"),
        row["event"],
        row["client"],
        row["operator"],
        row["account"],
        row["site_id"],
        row["detail_text"],
        row["previous_hash"],
    ]
    return hashlib.sha256(json.dumps(fields, ensure_ascii=True).encode()).hexdigest()


def record(
    conn: psycopg.Connection[Any],
    event: str,
    *,
    client: str,
    operator: str | None = None,
    account: str | None = None,
    site_id: int | None = None,
    detail: dict[str, Any],
) -> int:
    """Add an entry in the caller's transaction, so the action and its entry are saved together or not at all."""
    _refuse_secrets(detail)
    text = json.dumps(clean(detail), default=str)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        last = cur.execute("SELECT id, hash FROM audit ORDER BY id DESC LIMIT 1").fetchone()
        # PostgreSQL's own spelling of the JSON is hashed, because that is what verify() reads back.
        stored = cur.execute("SELECT (%s::jsonb)::text AS detail", (text,)).fetchone()
        row: dict[str, Any] = {
            "id": last["id"] + 1 if last else 1,
            "at": datetime.now(UTC),
            "event": event,
            "client": clean(client),
            "operator": clean(operator),
            "account": clean(account),
            "site_id": site_id,
            "detail_text": stored["detail"] if stored else text,
            "previous_hash": last["hash"] if last else GENESIS,
        }
        row["hash"] = _hash(row)
        cur.execute(
            "INSERT INTO audit (id, at, event, client, operator, account, site_id, detail, previous_hash, hash)"
            " VALUES (%(id)s, %(at)s, %(event)s, %(client)s, %(operator)s, %(account)s, %(site_id)s,"
            " %(detail_text)s::jsonb, %(previous_hash)s, %(hash)s)",
            row,
        )
    # It counts only once the caller's transaction is saved, which is not known here
    log.debug("Writing audit entry: %s", event)
    return int(row["id"])


def read_anchors(anchor_dir: Path) -> list[dict[str, Any]]:
    try:
        lines = (anchor_dir / ANCHOR_FILE).read_text("utf-8").splitlines()
    except FileNotFoundError:
        return []
    return [json.loads(line) for line in lines if line.strip()]


def anchor(conn: psycopg.Connection[Any], anchor_dir: Path, now: datetime | None = None) -> bool:
    """Write today's anchor once. Returns True when one was written."""
    day = (now or datetime.now(UTC)).astimezone(UTC).date().isoformat()
    if any(a["day"] == day for a in read_anchors(anchor_dir)):
        return False
    with conn.cursor(row_factory=dict_row) as cur:
        last = cur.execute("SELECT id, hash FROM audit ORDER BY id DESC LIMIT 1").fetchone()
    if not last:
        return False
    line = json.dumps({"day": day, "id": last["id"], "hash": last["hash"]})
    anchor_dir.mkdir(parents=True, exist_ok=True)
    with (anchor_dir / ANCHOR_FILE).open("a", encoding="utf-8") as file:
        file.write(line + "\n")
    log.info("Audit anchor %s", line)
    return True


def verify(conn: psycopg.Connection[Any], anchor_dir: Path) -> Verification:
    """Recalculate every hash and compare the chain with the daily anchors."""
    try:
        anchors = read_anchors(anchor_dir)
        expected = {int(a["id"]): str(a["hash"]) for a in anchors}
        last_day = str(anchors[-1]["day"]) if anchors else None
    except (ValueError, KeyError, TypeError):
        return Verification(False, 0, None, 0, None, "The file of daily audit marks is damaged")
    except OSError:
        return Verification(False, 0, None, 0, None, "The file of daily audit marks could not be read")
    count, previous, broken = 0, GENESIS, None
    with conn.cursor(name="audit_verify", row_factory=dict_row) as cur:
        cur.itersize = 2000
        cur.execute(
            "SELECT id, at, event, client, operator, account, site_id, detail::text AS detail_text,"
            " previous_hash, hash FROM audit ORDER BY id"
        )
        for row in cur:
            count += 1
            good = row["id"] == count and row["previous_hash"] == previous and row["hash"] == _hash(row)
            if not good or expected.pop(row["id"], row["hash"]) != row["hash"]:
                broken = min(count, row["id"])
                break
            previous = row["hash"]
    if broken is None and expected:
        broken = count + 1  # entries that a daily mark proves existed are gone
    if broken is not None:
        text = f"The audit trail was changed. The first missing or altered entry is {broken}."
        return Verification(False, count, broken, len(anchors), last_day, text)
    text = f"{count} entries are intact, compared with {len(anchors)} daily mark(s)."
    return Verification(True, count, None, len(anchors), last_day, text)
