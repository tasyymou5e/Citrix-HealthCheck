"""Network, logon and session host trends for one site."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends

from app import sites, trends
from app.db import Database
from app.routes.deps import db

router = APIRouter()
DEFAULT_PERIOD = timedelta(days=7)
LONGEST = timedelta(days=800)


@router.get("/api/trends")
def read_trends(
    site_id: int,
    database: Annotated[Database, Depends(db)],
    start: datetime | None = None,
    end: datetime | None = None,
    compare: bool = False,
) -> dict[str, Any]:
    """What app.trends.summarize() returns. The last seven days when no period is given."""
    now = datetime.now(UTC)
    last = min(_utc(end) if end else now, now)
    first = _utc(start) if start else last - DEFAULT_PERIOD
    if first >= last:
        raise sites.Invalid("The start of the period must be before its end, and not in the future")
    if last - first > LONGEST:
        raise sites.Invalid(f"Choose a period of at most {LONGEST.days} days")
    with database.connection() as conn:
        return trends.summarize(conn, sites.load(conn, site_id), first, last, compare)


def _utc(value: datetime) -> datetime:
    """A time without a zone is taken as UTC."""
    if not 2000 <= value.year < 9000:
        raise sites.Invalid("That date cannot be used")
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
