"""Profile sizes of one run, as a table or a CSV file, and the largest folders inside one profile."""

from __future__ import annotations

import csv
import io
import logging
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

import psycopg
from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import Field

from app import audit, logs, sites
from app.connect.smb import SmbShare
from app.models import RemoteError, Site, WindowsCredential
from app.packs import profiles as pack
from app.packs.profiles_scan import CPM, FSLOGIX, OFFICE, Scanner
from app.routes.core import Body, CallerDep, DbDep, SavedIn, VaultDep, WindowsIn, csv_cell, windows_account
from app.routes.deps import Caller
from app.runs import credential

router = APIRouter()
log = logging.getLogger("citrix_health.smb")
BREAKDOWN_SECONDS = 120
_reading = threading.BoundedSemaphore(2)

Sort = Literal["size", "growth", "age", "user", "folder", "engine"]
Issue = Literal[
    "any", "too_large", "stale", "cache", "incomplete", "duplicate", "containers", "links", "unknown_engine"
]
ISSUES = {
    "too_large": "Too large",
    "stale": "Possibly stale",
    "cache": "Large caches",
    "incomplete": "Incomplete",
    "duplicate": "FSLogix and Citrix profile",
    "containers": "Citrix containers",
    "links": "Linked folders not counted",
    "unknown_engine": "Engine not recognised",
}
COLUMNS = (
    "user",
    "engine",
    "root_path",
    "folder",
    "size_bytes",
    "size_gb",
    "growth_bytes",
    "days_since_last_write",
    "last_write",
    "file_count",
    "largest_folder",
    "largest_folder_bytes",
    "issues",
    "scanned_at",
)


def _limits(conn: psycopg.Connection[Any], site_id: int | None) -> dict[str, Any]:
    """The defaults of the checks, with the site's own limits."""
    limits: dict[str, Any] = {}
    for check in pack.CHECKS:
        limits |= check.thresholds
    row = conn.execute("SELECT thresholds FROM sites WHERE id = %s", (site_id,)).fetchone()
    own = row["thresholds"] if row else {}
    return limits | {key: value for key, value in own.items() if key in limits}


def _name(row: dict[str, Any]) -> str:
    """The user name to compare with. Empty when the row has none."""
    return (row["user"] or "").casefold()


def _issues(row: dict[str, Any], large_caches: set[str], both: set[str], limits: dict[str, Any]) -> list[str]:
    size, days = row["size_bytes"], row["days_since_last_write"]
    whole = pack.INCOMPLETE not in row["flags"]
    size_value = {"bytes": size, "complete": whole}
    age_value = {"days": days, "complete": whole}
    entity = f"{row['user']}|{row['root_path']}\\{row['folder']}"
    found = {
        "too_large": size is not None and pack.judge_size(size_value, limits).status == "warning",
        "stale": days is not None and whole and pack.judge_age(age_value, limits).status == "info",
        "cache": entity in large_caches,
        "incomplete": size is None or not whole,
        "duplicate": _name(row) in both,
        "containers": pack.CONTAINERS in row["flags"],
        "links": pack.LINKS in row["flags"],
        "unknown_engine": row["engine"] not in (FSLOGIX, OFFICE, CPM),
    }
    return [name for name, yes in found.items() if yes]


def _rows(conn: psycopg.Connection[Any], run_id: uuid.UUID) -> list[dict[str, Any]]:
    run = conn.execute("SELECT id, site_id, started_at FROM runs WHERE id = %s", (run_id,)).fetchone()
    if not run:
        raise sites.NotFound("That run does not exist")
    rows = conn.execute(
        "SELECT root_path, folder, username AS user, engine, size_bytes, file_count, last_write, largest_folder,"
        " largest_folder_bytes, flags, scanned_at FROM profiles WHERE run_id = %s",
        (run_id,),
    ).fetchall()
    if not rows:
        return []
    limits = _limits(conn, run["site_id"])
    caches = conn.execute(
        "SELECT entity FROM results WHERE run_id = %s AND check_id = 'PRO-09' AND status = 'warning'",
        (run_id,),
    ).fetchall()
    large = {r["entity"] for r in caches}
    first = min(r["scanned_at"] for r in rows)
    before = pack.previous_sizes(conn, run["site_id"], first) if run["site_id"] else {}
    engines: dict[str, set[str]] = {}
    for row in rows:
        engines.setdefault(_name(row), set()).add(row["engine"])
    both = {user for user, found in engines.items() if user and {FSLOGIX, CPM} <= found}
    for row in rows:
        old = before.get((row["root_path"], row["folder"]))
        whole = row["size_bytes"] is not None and pack.INCOMPLETE not in row["flags"]
        row["growth_bytes"] = row["size_bytes"] - old[0] if old and whole else None
        row["compared_with"] = old[1] if old and whole else None
        written = row["last_write"]
        row["days_since_last_write"] = max(0, (row["scanned_at"] - written).days) if written else None
        row["issues"] = _issues(row, large, both, limits)
    return rows


NUMBERS = {"size": "size_bytes", "growth": "growth_bytes", "age": "days_since_last_write"}


def _sorted(rows: list[dict[str, Any]], sort: str) -> list[dict[str, Any]]:
    """Numbers: largest first, unread last. Names: A to Z, no name last."""
    rows.sort(key=lambda r: (not r["user"], _name(r), r["root_path"], r["folder"]))
    if sort in NUMBERS:
        name = NUMBERS[sort]
        rows.sort(key=lambda r: (r[name] is None, -(r[name] or 0)))
    elif sort != "user":
        rows.sort(key=lambda r: r[sort].casefold())
    return rows


@router.get("/api/profiles")
def list_profiles(
    run_id: uuid.UUID,
    database: DbDep,
    sort: Sort = "size",
    issue: Issue | None = None,
    search: Annotated[str, Query(max_length=200)] = "",
    limit: Annotated[int, Query(ge=1, le=10000)] = 1000,
) -> dict[str, Any]:
    """`hidden` counts the rows of the run that are not in `rows`, by the filter or by the limit."""
    with database.connection() as conn:
        every = _rows(conn, run_id)
    counts = {name: sum(name in r["issues"] for r in every) for name in ISSUES}
    text = search.strip().casefold()
    wanted = [
        r
        for r in every
        if (issue is None or (r["issues"] if issue == "any" else issue in r["issues"]))
        and (not text or text in f"{r['user'] or ''}\n{r['root_path']}\\{r['folder']}".casefold())
    ]
    shown = _sorted(wanted, sort)[:limit]
    return {
        "run_id": run_id,
        "total": len(every),
        "matching": len(wanted),
        "shown": len(shown),
        "hidden": len(every) - len(shown),
        "size_bytes": sum(r["size_bytes"] or 0 for r in every),
        "unread": sum(r["size_bytes"] is None for r in every),
        "users": len({_name(r) for r in every if r["user"]}),
        "issues": [{"id": name, "title": ISSUES[name], "count": n} for name, n in counts.items()],
        "rows": shown,
    }


def _csv(rows: list[dict[str, Any]]) -> Iterator[str]:
    yield "\ufeff" + ",".join(COLUMNS) + "\r\n"
    for row in rows:
        size = row["size_bytes"]
        row["size_gb"] = None if size is None else round(size / pack.GB, 2)
        row["issues"] = "; ".join(ISSUES[name] for name in row["issues"])
        line = io.StringIO()
        # A shrinking profile is a negative number of ours, not text to make safe.
        cells = [row[c] if c == "growth_bytes" else csv_cell(row[c]) for c in COLUMNS]
        csv.writer(line).writerow(cells)
        yield line.getvalue()


@router.get("/api/profiles.csv")
def profiles_csv(run_id: uuid.UUID, who: CallerDep, database: DbDep) -> StreamingResponse:
    with database.connection() as conn:
        rows = _sorted(_rows(conn, run_id), "size")
        audit.record(
            conn,
            "report.downloaded",
            client=who.client,
            operator=who.operator,
            detail={"report": "profiles", "format": "csv", "run_id": str(run_id), "rows": len(rows)},
        )
    name = f"profiles-{datetime.now(UTC):%Y%m%d-%H%M}.csv"
    return StreamingResponse(
        _csv(rows),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


# Breakdown of one profile ---------------------------------------------------
class BreakdownIn(Body):
    site_id: int
    root_path: Annotated[str, Field(min_length=5, max_length=400)]
    folder: Annotated[str, Field(min_length=1, max_length=1000)]
    windows: WindowsIn | SavedIn


def _share_of(site: Site, root: str) -> dict[str, str]:
    wanted = root.rstrip("\\").casefold()
    for share in site.get("profile_shares"):
        if share["path"].rstrip("\\").casefold() == wanted:
            return share
    raise sites.Invalid("That share is not one of this site's profile shares")


def _folder(value: str) -> str:
    parts = value.split("\\")
    if any(p.strip(" .") == "" or not p.isprintable() or set(p) & set('/:*?"<>|') for p in parts):
        raise sites.Invalid("That is not a folder inside the share")
    if parts[-1].casefold().endswith((".vhd", ".vhdx")):
        raise sites.Invalid(
            "This profile is one container file. This app never opens a container to look inside"
        )
    return value


@router.post("/api/profiles/breakdown")
def breakdown(
    body: BreakdownIn, request: Request, who: CallerDep, database: DbDep, safe: VaultDep
) -> dict[str, Any]:
    """The largest folders in one profile. Reads folder listings only, and stops after two minutes."""
    folder = _folder(body.folder)
    with database.connection() as conn:
        site = sites.load(conn, body.site_id)
        share = _share_of(site, body.root_path)
        account = credential(conn, safe, site, "windows", windows_account(body.windows))
    if not _reading.acquire(blocking=False):
        raise sites.Invalid("Two profiles are being read already. Try again in a moment")
    try:
        with logs.about(site):
            return _breakdown(request, who, site, share, folder, account)
    finally:
        _reading.release()


def _breakdown(
    request: Request, who: Caller, site: Site, share: dict[str, str], folder: str, account: WindowsCredential
) -> dict[str, Any]:
    # The password is proved on this file server only, so a refusal is counted once and in one place.
    shares_only = replace(site, config={"profile_shares": [share]})
    request.app.state.engine.sign_in.windows(shares_only, account, who)
    with request.app.state.db.connection() as conn:
        audit.record(
            conn,
            "profile.read",
            client=who.client,
            operator=who.operator,
            account=account.username,
            site_id=site.id,
            detail={"root_path": share["path"], "folder": folder},
        )
    connection = SmbShare(account)
    timer = threading.Timer(BREAKDOWN_SECONDS + 15, connection.close)
    timer.daemon = True
    timer.start()
    try:
        # Not the folder: its name is a person's name. The audit trail holds it.
        with logs.timed(log, f"Reading of one profile on {share['path']}", share=share["path"]):
            found = _read(connection, share, folder)
        return {"root_path": share["path"], "folder": folder} | found
    except RemoteError as err:
        raise sites.Invalid(f"The profile could not be read: {err}") from err
    finally:
        timer.cancel()
        connection.close()


def _read(connection: SmbShare, share: dict[str, str], folder: str) -> dict[str, Any]:
    ends = time.monotonic() + BREAKDOWN_SECONDS
    scanner = Scanner(connection, share["path"], share.get("engine", "auto"))
    return scanner.breakdown(folder, stop=lambda: time.monotonic() > ends)
