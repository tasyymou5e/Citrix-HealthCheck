"""The app's own log: reading, downloading and clearing it."""

from __future__ import annotations

import csv
import io
import json
import logging
import uuid
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import chain, islice
from typing import Annotated, Any, Literal

import psycopg
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from psycopg_pool import PoolClosed

from app import audit, logs
from app.logs import LARGEST, Filter, LogStore, visible
from app.routes.core import CallerDep, DbDep, csv_cell

router = APIRouter()
log = logging.getLogger(logs.ROOT)
Level = Literal["debug", "info", "warning", "error"]
Area = Literal[
    "app",
    "web",
    "database",
    "runs",
    "checks",
    "winrm",
    "smb",
    "monitor",
    "cloud",
    "probe",
    "signin",
    "schedule",
    "notify",
    "reports",
    "audit",
    "library",
]
Sort = Literal["at", "level", "area", "site", "message", "duration"]
COLUMNS = "id at level area site_id site_name run_id message duration_ms detail".split()
CHUNK = 500  # rows sent at once


def _store(request: Request) -> LogStore:
    return request.app.state.logs


def _filter(
    level: Level = "debug",
    area: Area | None = None,
    site_id: Annotated[int | None, Query(ge=0, le=LARGEST)] = None,
    run_id: uuid.UUID | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    q: Annotated[str, Query(max_length=500)] = "",
    upto: Annotated[int | None, Query(ge=0, le=LARGEST)] = None,
) -> Filter:
    return Filter(level, area, site_id, str(run_id) if run_id else None, since, until, q, upto)


@dataclass(frozen=True)
class Order:
    sort: Sort = "at"
    dir: Literal["asc", "desc"] = "desc"

    @property
    def descending(self) -> bool:
        return self.dir == "desc"


StoreDep = Annotated[LogStore, Depends(_store)]
FilterDep = Annotated[Filter, Depends(_filter)]
OrderDep = Annotated[Order, Depends()]


@router.get("/api/logs")
def read(
    store: StoreDep,
    wanted: FilterDep,
    order: OrderDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0, le=LARGEST)] = 0,
) -> dict[str, Any]:
    """Needs nothing from PostgreSQL, so it also works while that is down."""
    return store.page(wanted, order.sort, order.descending, limit, offset)


# Downloads ---------------------------------------------------------------------
def _csv_lines(rows: Iterable[dict[str, Any]]) -> Iterator[str]:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(COLUMNS)
    for row in rows:
        cells = row | {"detail": json.dumps(row["detail"], ensure_ascii=False)}
        writer.writerow([csv_cell(cells[name]) for name in COLUMNS])
        yield buffer.getvalue()
        buffer.seek(0)
        buffer.truncate()
    yield buffer.getvalue()  # only the heading, when there is no row


def _text_lines(rows: Iterable[dict[str, Any]]) -> Iterator[str]:
    for row in rows:
        parts = [row["at"], row["level"].upper().ljust(7), row["area"].ljust(8)]
        if row["site_name"]:
            parts.append(f"[{_one_line(row['site_name'])}]")
        parts.append(_one_line(row["message"]))
        if row["duration_ms"] is not None:
            parts.append(f"({row['duration_ms']:g} ms)")
        if row["run_id"]:
            parts.append(f"run={row['run_id']}")
        if row["detail"]:
            parts.append(visible(json.dumps(row["detail"], ensure_ascii=False)))
        yield " ".join(parts) + "\n"


def _one_line(text: str) -> str:
    """So that a text from outside cannot look like an entry of its own, nor hide a part of it."""
    return visible(text)


def _in_chunks(lines: Iterable[str]) -> Iterator[str]:
    waiting: list[str] = []
    for line in lines:
        waiting.append(line)
        if len(waiting) >= CHUNK:
            yield "".join(waiting)
            waiting.clear()
    yield "".join(waiting)


def _download(
    kind: Literal["csv", "txt"], store: LogStore, wanted: Filter, order: Order, who: Any, database: Any
) -> StreamingResponse:
    rows = store.every(wanted, order.sort, order.descending)
    first = list(islice(rows, 1))  # so that a log that cannot be read or sorted says so now, not in the file
    used = {
        "level": wanted.level,
        "area": wanted.area,
        "site_id": wanted.site_id,
        "run_id": wanted.run_id,
        "since": wanted.since and wanted.since.isoformat(),
        "until": wanted.until and wanted.until.isoformat(),
        "words": bool(wanted.q.strip()),  # not which: a person may look for a name
        "sort": f"{order.sort} {order.dir}",
    }
    detail = {"format": kind} | {name: value for name, value in used.items() if value not in (None, False)}
    try:
        with database.connection() as conn:
            audit.record(
                conn,
                "logs.exported",
                client=who.client,
                operator=who.operator,
                site_id=wanted.site_id,
                detail=detail,
            )
    except (psycopg.OperationalError, psycopg.InterfaceError, PoolClosed):
        # The log is needed most when the database is down, so it then keeps this entry itself
        text = "The log was downloaded. The audit trail could not be written"
        logs.note(log, logging.WARNING, text, client=who.client, operator=who.operator, asked=detail)
    every = chain(first, rows)
    lines = _csv_lines(every) if kind == "csv" else _text_lines(every)
    name = f"logs-{datetime.now(UTC):%Y%m%d-%H%M}.{kind}"

    def content() -> Iterator[bytes]:
        yield "\ufeff".encode()  # so that Excel and Notepad read it as UTF-8
        for part in _in_chunks(lines):
            yield part.encode()

    return StreamingResponse(
        content(),
        media_type="text/csv; charset=utf-8" if kind == "csv" else "text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.get("/api/logs.csv")
def as_csv(
    store: StoreDep, wanted: FilterDep, order: OrderDep, who: CallerDep, database: DbDep
) -> StreamingResponse:
    return _download("csv", store, wanted, order, who, database)


@router.get("/api/logs.txt")
def as_text(
    store: StoreDep, wanted: FilterDep, order: OrderDep, who: CallerDep, database: DbDep
) -> StreamingResponse:
    return _download("txt", store, wanted, order, who, database)


@router.delete("/api/logs")
def clear(store: StoreDep, who: CallerDep, database: DbDep) -> dict[str, int]:
    """The audit trail keeps who did it and how much there was. It is written first, or nothing is cleared."""
    store.flush()
    upto, count = store.last()
    with database.connection() as conn:
        audit.record(
            conn, "logs.cleared", client=who.client, operator=who.operator, detail={"entries": count}
        )
    store.clear(upto)  # after the audit trail is saved, which other work waits for
    logs.note(log, logging.WARNING, "The log was cleared", entries=count)
    return {"entries": count}
