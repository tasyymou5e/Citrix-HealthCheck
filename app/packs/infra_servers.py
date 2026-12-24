"""Packs `controllers`, `connectors` and `storefront`: the servers that carry the site."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.context import Context
from app.models import RemoteError
from app.packs import infra_farm as farm
from app.packs.infra_checks import CONNECTOR_FACTS, CONTROLLER_FACTS, STOREFRONT_FACTS, ids
from app.packs.server_facts import collect_server_facts, unique

SiteName = Callable[[Context], str]
FARM_CHECKS = ("DDC-01", "DDC-05", "DDC-06", "DDC-07", "DDC-23")
NOT_LISTED = "The site does not list this controller. Check its name in the site settings"
NOT_ENTERED = "Not read. Add this controller in the site settings to check the server itself"


def _short(name: str) -> str:
    return name.split(".")[0].casefold()


def match(entered: str, rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The controller the entered name means. A short name matches when only one controller has it."""
    wanted = entered.casefold()
    for row in rows:
        machine = str(row.get("MachineName") or "").rsplit("\\", 1)[-1]
        if wanted in (str(row.get("DNSName") or "").casefold(), machine.casefold()):
            return row
    if "." in entered:
        return None
    found = [row for row in rows if _short(str(row.get("DNSName") or "")) == wanted]
    return found[0] if len(found) == 1 else None


def _farm_side(ctx: Context, entity: str, row: dict[str, Any]) -> None:
    farm.observe(ctx, "DDC-01", entity, row, "ControllerVersion")
    farm.observe(ctx, "DDC-05", entity, row, "State")
    farm.observe(ctx, "DDC-06", entity, row, "DesktopsRegistered")
    farm.observe(ctx, "DDC-07", entity, row, "ActiveSiteServices", blank=[])
    farm.report_site_name(ctx, "DDC-23", [entity])


def collect_controllers(ctx: Context) -> None:
    entered = unique(ctx.site.get("controllers"))
    if not entered:
        ctx.failed(ids("DDC"), ctx.site.name, farm.NO_CONTROLLERS)
        return
    try:
        rows = farm.controllers(ctx)
    except RemoteError as err:
        for host in entered:
            ctx.failed(FARM_CHECKS, host, err)
    else:
        _match_controllers(ctx, entered, rows)
    collect_server_facts(ctx, entered, (), CONTROLLER_FACTS)


def _match_controllers(ctx: Context, entered: list[str], rows: list[dict[str, Any]]) -> None:
    left = list(rows)
    for host in entered:
        row = match(host, left)
        if row is None:
            ctx.failed(FARM_CHECKS, host, NOT_LISTED)
        else:
            left.remove(row)
            _farm_side(ctx, host, row)
    for name, row in farm.named(left, "DNSName"):
        _farm_side(ctx, name, row)
        ctx.na(CONTROLLER_FACTS.values(), name, NOT_ENTERED)


def _servers(
    ctx: Context, servers: list[str], what: str, patterns: tuple[str, ...], facts: dict[str, str], prefix: str
) -> list[str]:
    entered = unique(servers)
    if not entered:
        ctx.na(ids(prefix), ctx.site.name, f"No {what} are entered in the site settings")
    else:
        collect_server_facts(ctx, entered, patterns, facts)
    return entered


def collect_connectors(ctx: Context, site_name: SiteName = farm.site_name) -> None:
    """On Citrix Cloud, pass a `site_name` that reads the name from there."""
    entered = _servers(
        ctx, ctx.site.get("cloud_connectors"), "cloud connectors", ("Citrix*",), CONNECTOR_FACTS, "CC"
    )
    farm.report_site_name(ctx, "CC-20", entered, site_name)


def collect_storefront(ctx: Context, site_name: SiteName = farm.site_name) -> None:
    """On Citrix Cloud, pass a `site_name` that reads the name from there."""
    entered = _servers(
        ctx,
        ctx.site.get("storefront_servers"),
        "StoreFront servers",
        ("Citrix*", "W3SVC*"),
        STOREFRONT_FACTS,
        "SF",
    )
    farm.report_site_name(ctx, "SF-19", entered, site_name)
