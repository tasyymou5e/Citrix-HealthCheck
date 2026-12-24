"""Profile clean-ups: options, preview, cleaning, results, and the files that keep caches out of profiles."""

from __future__ import annotations

import csv
import io
import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import Field, StrictBool, ValidationError

from app import audit, sites
from app.cleanup import HOST_LISTS, PREVIEW_HOURS, Cleaner, shares_of
from app.cleanup_files import FILES
from app.cleanup_work import CACHES, KINDS, verb
from app.models import RemoteError
from app.routes.core import Body, CallerDep, DbDep, SavedIn, VaultDep, WindowsIn, csv_cell, windows_account
from app.runs import credential

router = APIRouter()
SHOWN = 500
MAX_ITEMS = 100_000
COLUMNS = (
    "path",
    "username",
    "state",
    "reason",
    "bytes",
    "files",
    "last_write",
    "chosen",
    "result",
    "result_text",
    "freed",
    "done_at",
)
Kind = Literal["caches", "orphans", "containers"]
Cache = Literal["temp", "crash", "graphics", "chrome", "edge", "teams"]


class CachesIn(Body):
    caches: list[Cache] = Field(min_length=1, max_length=len(CACHES))


class OrphansIn(Body):
    inactive_days: int = Field(90, ge=30, le=3650)
    action: Literal["archive", "delete"] = "archive"


class ContainersIn(Body):
    least_gb: float = Field(5, ge=1, le=2048, allow_inf_nan=False)


SETTINGS: dict[str, type[Body]] = {"caches": CachesIn, "orphans": OrphansIn, "containers": ContainersIn}


class PreviewIn(Body):
    site_id: int
    kind: Kind
    root_path: str = Field(max_length=400)
    settings: dict[str, Any] = {}
    windows: WindowsIn | SavedIn | None = None


class CleanIn(Body):
    items: list[Annotated[int, Field(ge=1)]] = Field(min_length=1, max_length=MAX_ITEMS)
    confirm: str = Field(max_length=100)
    nobody_signed_in: StrictBool = False
    windows: WindowsIn | SavedIn | None = None


class ReadinessIn(Body):
    site_id: int
    windows: WindowsIn | SavedIn | None = None


def _settings(kind: str, given: dict[str, Any]) -> dict[str, Any]:
    try:
        found = SETTINGS[kind](**given).model_dump()
    except (ValidationError, TypeError) as err:
        what = (
            ", ".join(str(e["loc"][0]) for e in err.errors() if e["loc"])
            if isinstance(err, ValidationError)
            else ""
        )
        raise sites.Invalid(f"These settings of the clean-up are not right: {what or 'unknown'}") from err
    if kind == "caches":
        found["caches"] = [key for key in CACHES if key in found["caches"]]
    return found


def _cleaner(request: Request) -> Cleaner:
    return request.app.state.cleaner


@router.get("/api/cleanup/options")
def options(site_id: int, database: DbDep) -> dict[str, Any]:
    with database.connection() as conn:
        site = sites.load(conn, site_id)
    shares = shares_of(site)
    return {
        "kinds": [
            {
                "id": key,
                "title": kind.title,
                "shares": [s for s in shares if s["engine"] in kind.engines],
            }
            for key, kind in KINDS.items()
        ],
        "caches": [
            {"id": key, "title": title, "folders": folders} for key, (title, folders) in CACHES.items()
        ],
        "sample": site.kind == "demo",
        "domain_controller": site.get("domain_controller"),
        "session_hosts": len(site.get("sampled_hosts")),
        "files": list(FILES),
    }


@router.get("/api/cleanup/files/{name}")
def file(name: str) -> Response:
    if name not in FILES:
        raise sites.NotFound("There is no such file")
    kind, make = FILES[name]
    return Response(
        make(), media_type=kind, headers={"Content-Disposition": f'attachment; filename="{name}"'}
    )


@router.post("/api/cleanup/preview", status_code=201)
def preview(body: PreviewIn, request: Request, who: CallerDep) -> dict[str, Any]:
    settings = _settings(body.kind, body.settings)
    job = _cleaner(request).preview(
        body.site_id, body.kind, body.root_path, settings, windows_account(body.windows), who
    )
    return {"id": job}


@router.post("/api/cleanup/readiness")
def readiness(
    body: ReadinessIn, request: Request, who: CallerDep, database: DbDep, vault: VaultDep
) -> dict[str, Any]:
    """Whether FSLogix can shrink containers by itself on the session hosts of the site. Only reads."""
    with database.connection() as conn:
        site = sites.load(conn, body.site_id)
        hosts = site.get("sampled_hosts")
        if not hosts:
            raise sites.Invalid("Enter session hosts in the site's settings first")
        account = credential(conn, vault, site, "windows", windows_account(body.windows))
    if account is None:
        raise sites.Invalid("Enter a Windows account")
    own: dict[str, Any] = {key: "" if key == "license_server" else [] for key in HOST_LISTS}
    narrowed = replace(site, config=site.config | own | {"sampled_hosts": hosts})
    shell = request.app.state.engine.sign_in.windows(narrowed, account, who)
    found = []
    for host in hosts[:20]:
        try:
            rows = shell.run(host, "clean_readiness", {}, 60)
        except RemoteError as err:
            if err.kind == "auth":
                raise sites.Invalid(f"{host}: {err}") from err
            found.append({"host": host, "error": str(err)})
            continue
        found.append({"host": host, "values": {r["key"]: r for r in rows if "key" in r}})
    return {"hosts": found, "left_out": max(0, len(hosts) - 20)}


def _public(row: dict[str, Any], request: Request) -> dict[str, Any]:
    until = row["previewed_at"] + timedelta(hours=PREVIEW_HOURS) if row["status"] == "ready" else None
    return row | {
        "good_until": until,
        "expired": bool(until and until < datetime.now(UTC)),
        "stopping": _cleaner(request).stopping(row["id"]),
        "verb": verb(row["kind"], row["settings"]),
        "title": KINDS[row["kind"]].title,
        "progress": _cleaner(request).progress(row["id"]),
    }


SUMMARY = """
SELECT c.*, i.* FROM cleanups c LEFT JOIN LATERAL (
  SELECT count(*) AS items, count(*) FILTER (WHERE state = 'ready') AS ready,
    count(*) FILTER (WHERE state = 'kept') AS kept, count(*) FILTER (WHERE state = 'unknown') AS unknown,
    sum(bytes) FILTER (WHERE state = 'ready')::bigint AS ready_bytes,
    count(*) FILTER (WHERE chosen) AS chosen, count(*) FILTER (WHERE result = 'done') AS done,
    count(*) FILTER (WHERE result = 'partly') AS partly, count(*) FILTER (WHERE result = 'skipped') AS skipped,
    count(*) FILTER (WHERE result = 'failed') AS failed, coalesce(sum(freed), 0)::bigint AS freed
  FROM cleanup_items WHERE cleanup_id = c.id
) i ON true
"""


@router.get("/api/cleanup")
def history(site_id: int, request: Request, database: DbDep) -> list[dict[str, Any]]:
    with database.connection() as conn:
        rows = conn.execute(
            SUMMARY + " WHERE c.site_id = %s ORDER BY c.created_at DESC LIMIT 50", (site_id,)
        ).fetchall()
    return [_public(row, request) for row in rows]


@router.get("/api/cleanup/{job_id}")
def one(job_id: uuid.UUID, request: Request, database: DbDep) -> dict[str, Any]:
    """The first items, those that can be cleaned before the others."""
    with database.connection() as conn:
        row = conn.execute(SUMMARY + " WHERE c.id = %s", (job_id,)).fetchone()
        if not row:
            raise sites.NotFound("That clean-up does not exist")
        items = conn.execute(
            "SELECT n, path, username, state, reason, bytes, files, last_write, chosen, result, result_text, freed,"
            " done_at FROM cleanup_items WHERE cleanup_id = %s"
            " ORDER BY chosen DESC, state <> 'ready', state <> 'unknown', bytes DESC NULLS LAST, n LIMIT %s",
            (job_id, SHOWN),
        ).fetchall()
        ready = conn.execute(
            "SELECT n FROM cleanup_items WHERE cleanup_id = %s AND state = 'ready' ORDER BY n", (job_id,)
        ).fetchall()
    numbers = [r["n"] for r in ready] if row["status"] == "ready" else []
    return _public(row, request) | {"list": items, "shown": len(items), "ready_ns": numbers}


@router.post("/api/cleanup/{job_id}/clean")
def clean(job_id: uuid.UUID, body: CleanIn, request: Request, who: CallerDep) -> dict[str, Any]:
    _cleaner(request).clean(
        job_id, body.items, body.confirm, body.nobody_signed_in, windows_account(body.windows), who
    )
    return {"id": job_id}


@router.post("/api/cleanup/{job_id}/cancel")
def cancel(job_id: uuid.UUID, request: Request, who: CallerDep) -> dict[str, bool]:
    return {"cancelled": _cleaner(request).cancel(job_id, who)}


@router.get("/api/cleanup/{job_id}/csv")
def as_csv(job_id: uuid.UUID, who: CallerDep, database: DbDep) -> StreamingResponse:
    with database.connection() as conn:
        row = conn.execute("SELECT * FROM cleanups WHERE id = %s", (job_id,)).fetchone()
        if not row:
            raise sites.NotFound("That clean-up does not exist")
        count = conn.execute(
            "SELECT count(*) AS n FROM cleanup_items WHERE cleanup_id = %s", (job_id,)
        ).fetchone()
        audit.record(
            conn,
            "cleanup.exported",
            client=who.client,
            operator=who.operator,
            site_id=row["site_id"],
            detail={"cleanup_id": str(job_id), "rows": count["n"] if count else 0},
        )

    def lines() -> Iterator[str]:
        yield "\ufeff" + ",".join(("root_path", *COLUMNS)) + "\r\n"
        with database.connection() as conn, conn.cursor(name="cleanup_csv") as cur:
            cur.execute("SELECT * FROM cleanup_items WHERE cleanup_id = %s ORDER BY n", (job_id,))
            for item in cur:
                line = io.StringIO()
                csv.writer(line).writerow([csv_cell(row["root_path"]), *(csv_cell(item[c]) for c in COLUMNS)])
                yield line.getvalue()

    name = f"cleanup-{row['kind']}-{datetime.now(UTC):%Y%m%d-%H%M}.csv"
    return StreamingResponse(
        lines(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
