"""Downloads of the run report and the trend report."""

from __future__ import annotations

import hashlib
import logging
import threading
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from fastapi.responses import Response

from app import audit, report, settings, sites
from app.db import Database
from app.logs import timed
from app.routes import trends as trend_routes
from app.routes.core import CallerDep, DbDep
from app.routes.deps import Caller

router = APIRouter()
Kind = Literal["html", "docx"]
TYPES = {
    "html": "text/html; charset=utf-8",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
# For a browser that shows the file instead of saving it. The page has its own, stricter policy in a meta tag.
POLICY = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'; sandbox"
# A report of a large site takes some hundreds of MB while it is made
log = logging.getLogger("citrix_health.reports")
_making = threading.BoundedSemaphore(2)


@router.get("/api/reports/runs/{run_id}.{kind}")
def run_report(
    run_id: uuid.UUID,
    kind: Kind,
    who: CallerDep,
    database: DbDep,
    errors_only: bool = False,
    mask_users: bool | None = None,
    trend_days: Annotated[int, Query(ge=0, le=trend_routes.LONGEST.days)] = 0,
) -> Response:
    """The user names are masked as the settings say, unless the address says otherwise."""
    with database.connection() as conn:
        masked = _mask(conn, mask_users)
        run = conn.execute("SELECT site_id FROM runs WHERE id = %s", (run_id,)).fetchone()
    spec = report.ReportSpec(run_id=run_id, errors_only=errors_only, mask_users=masked, trend_days=trend_days)
    detail = {"run_id": str(run_id), "errors_only": errors_only, "trend_days": trend_days}
    return _download(database, who, spec, kind, run["site_id"] if run else None, {"report": "run"} | detail)


@router.get("/api/reports/trends.{kind}")
def trend_report(
    kind: Kind,
    site_id: int,
    who: CallerDep,
    database: DbDep,
    start: datetime | None = None,
    end: datetime | None = None,
    compare: bool = False,
    mask_users: bool | None = None,
) -> Response:
    now = datetime.now(UTC)
    last = min(trend_routes._utc(end) if end else now, now)
    first = trend_routes._utc(start) if start else last - trend_routes.DEFAULT_PERIOD
    if first >= last:
        raise sites.Invalid("The start of the period must be before its end, and not in the future")
    if last - first > trend_routes.LONGEST:
        raise sites.Invalid(f"Choose a period of at most {trend_routes.LONGEST.days} days")
    with database.connection() as conn:
        masked = _mask(conn, mask_users)
    spec = report.ReportSpec(
        site_id=site_id, start=first, end=last, compare=compare, mask_users=masked, made_by=who.operator
    )
    detail = {"report": "trends", "start": first.isoformat(), "end": last.isoformat(), "compare": compare}
    return _download(database, who, spec, kind, site_id, detail)


def _mask(conn: Any, asked: bool | None) -> bool:
    return bool(settings.stored(conn)["report"]["mask_users"]) if asked is None else asked


def _download(
    database: Database,
    who: Caller,
    spec: report.ReportSpec,
    kind: Kind,
    site_id: int | None,
    detail: dict[str, Any],
) -> Response:
    what = f"Report made: {detail['report']}, {kind}"
    with _making, timed(log, what, logging.INFO, run=detail.get("run_id")) as found:
        with database.connection() as conn:
            made = report.build(conn, spec)
        content = report.to_html(made) if kind == "html" else report.to_docx(made)
        found["bytes"] = len(content)
    name = f"{made.file_name}.{kind}"
    # The entry is saved before the file leaves. When it cannot be saved, there is no file either.
    with database.connection() as conn:
        audit.record(
            conn,
            "report.downloaded",
            client=who.client,
            operator=who.operator,
            site_id=site_id,
            detail=detail
            | {
                "format": kind,
                "mask_users": spec.mask_users,
                "name": name,
                "bytes": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
            },
        )
    return Response(
        content,
        media_type=TYPES[kind],
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Content-Security-Policy": POLICY,
            "Cache-Control": "no-store",
        },
    )
