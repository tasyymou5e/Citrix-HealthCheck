"""Reads the Citrix site from the first controller that can give it. Each part is read once per run."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from app.context import Context
from app.models import RemoteError
from app.packs.server_facts import NO_VALUE

Row = dict[str, Any]
AUDIT_DAYS = 30
FAILURE_HOURS = 12
UNUSED_DAYS = 90
NO_CONTROLLERS = "No controllers are entered. Add at least one in the site settings"
SITE_SECONDS = 120
READ_SECONDS = 600


def _site_rows(ctx: Context) -> tuple[str, list[Row]]:
    """The first controller that can read the site, and what it gave."""
    controllers = ctx.site.get("controllers")
    if not controllers:
        raise RemoteError("missing_tool", NO_CONTROLLERS)
    problems = []
    last: RemoteError | None = None
    for host in controllers:
        ctx.check_cancelled()
        try:
            rows = ctx.ps.run(host, "infra_farm", {"read": "site"}, timeout=SITE_SECONDS)
        except RemoteError as err:
            if err.kind == "auth":
                raise  # trying the same password elsewhere could lock the account
            problems.append(f"{host}: {err}")
            last = err
            continue
        site = next((r for r in rows if r.get("key") == "site"), {"error": NO_VALUE})
        if "error" not in site:
            return host, rows
        problems.append(f"{host}: {site['error']}")
        last = RemoteError("script", site["error"])
    kind = last.kind if last else "script"
    raise RemoteError(kind, "No controller could read the site. " + ". ".join(problems))


def working_controller(ctx: Context) -> str:
    return ctx.cached("infra:site", lambda: _site_rows(ctx))[0]


def site_rows(ctx: Context) -> list[Row]:
    return ctx.cached("infra:site", lambda: _site_rows(ctx))[1]


def site(ctx: Context) -> Row:
    """The properties of the site, by their Citrix names."""
    return next(r["value"] for r in site_rows(ctx) if r.get("key") == "site")


def site_name(ctx: Context) -> str:
    if ctx.site.kind == "cloud":
        raise RemoteError("missing_tool", "The site name comes from Citrix Cloud, which was not read")
    name = site(ctx).get("Name")
    if not name:
        raise RemoteError("script", "Citrix returned no site name")
    return str(name)


def controllers(ctx: Context) -> list[Row]:
    rows = site_rows(ctx)
    failure = next((r for r in rows if r.get("key") == "controllers"), None)
    if failure:
        raise RemoteError("script", failure["error"])
    return [r for r in rows if r.get("row") == "controller"]


def read(ctx: Context, part: str, row: str, **params: Any) -> list[Row]:
    """The rows of one part of the site, such as read(ctx, "tags", "tag")."""

    def run() -> list[Row]:
        host = working_controller(ctx)
        ctx.progress(f"Reading {part} from {host}")
        return ctx.ps.run(host, "infra_farm", {"read": part, **params}, timeout=READ_SECONDS)

    return [r for r in ctx.cached(f"infra:{part}", run) if r.get("row") == row]


def audit(ctx: Context) -> list[Row]:
    return read(ctx, "audit", "change", days=AUDIT_DAYS)


def who_changed(ctx: Context, target: str) -> str | None:
    """The user of the newest maintenance mode change to `target`. None when it is not known."""
    try:
        entries = [r for r in audit(ctx) if str(r.get("target")).casefold() == target.casefold()]
    except RemoteError:
        return None
    if not entries:
        return None
    return max(entries, key=lambda r: str(r.get("started"))).get("user") or None


def missing(row: Row, name: str) -> str:
    """Why a property has no value."""
    if name in row:
        return NO_VALUE
    return f"This version of Citrix does not report {name}"


def observe(ctx: Context, check: str, entity: str, row: Row, name: str, blank: Any = None) -> None:
    """Report one property. An empty property is `blank`, or a failed reading when no `blank` is given."""
    value = row.get(name)
    if value is None and name in row:
        value = blank
    if value is None:
        ctx.failed(check, entity, missing(row, name))
    else:
        ctx.observe(check, entity, value)


def observe_all(ctx: Context, check: str, entity: str, row: Row, names: dict[str, str]) -> None:
    """Report several properties as one value {key: property}. One that is missing fails the check."""
    lost = next((name for name in names.values() if row.get(name) is None), None)
    if lost:
        ctx.failed(check, entity, missing(row, lost))
    else:
        ctx.observe(check, entity, {key: row[name] for key, name in names.items()})


def report_site_name(ctx: Context, check: str, entities: Iterable[str], name_of: Any = site_name) -> None:
    for entity in entities:
        try:
            ctx.observe(check, entity, name_of(ctx))
        except RemoteError as err:
            ctx.failed(check, entity, err)


def named(rows: Iterable[Row], *keys: str) -> list[tuple[str, Row]]:
    """Each row with a readable name that no other row has."""
    result: dict[str, Row] = {}
    for row in rows:
        first = name = "|".join(str(row.get(key) or "not known") for key in keys)
        count = 1
        while name in result:
            count += 1
            name = f"{first} ({count})"
        result[name] = row
    return list(result.items())
