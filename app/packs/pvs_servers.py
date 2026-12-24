"""Reads each PVS server: its state in the farm, and the shared Windows server facts."""

from __future__ import annotations

from typing import Any

from app.context import Context
from app.models import RemoteError
from app.packs.pvs_farm import FARM, NO_SERVERS, read
from app.packs.server_facts import collect_server_facts, unique

FACTS = {
    "ping": "PVS-02",
    "service:soapserver": "PVS-03",
    "service:StreamService": "PVS-04",
    "service:BNTFTP": "PVS-05",
    "cpu": "PVS-06",
    "memory_percent": "PVS-07",
    "disks": "PVS-08",
}
HOST_CHECKS = tuple(FACTS.values())
STATE_CHECKS = {"PVS-09": "status", "PVS-10": "device_count"}
FARM_SIDE = ("PVS-01", *STATE_CHECKS)
SERVER_CHECKS = ("PVS-01", *HOST_CHECKS, *STATE_CHECKS)


def _match(name: str, entered: list[str]) -> str | None:
    """The entered name for a farm server: the same name, or the same computer name before the first dot."""
    wanted = name.casefold()
    for host in entered:
        if host.casefold() == wanted:
            return host
    short = [host for host in entered if host.split(".")[0].casefold() == wanted.split(".")[0]]
    return short[0] if len(short) == 1 else None


def _report_state(ctx: Context, entity: str, row: dict[str, Any]) -> None:
    ctx.observe("PVS-01", entity, row.get("name"))
    for check, key in STATE_CHECKS.items():
        if "error" in row:
            ctx.failed(check, entity, row["error"])
        else:
            ctx.observe(check, entity, row.get(key))


def _farm_side(ctx: Context, entered: list[str]) -> None:
    try:
        rows = [r for r in read(ctx, "servers") if r.get("row") == "server"]
    except RemoteError as err:
        for host in entered:
            ctx.failed(FARM_SIDE, host, err)
        return
    left = list(entered)
    for row in rows:
        name = str(row.get("name"))
        host = _match(name, left)
        if host is None:
            # The account goes only to servers that were entered for the site.
            ctx.failed(HOST_CHECKS, name, "Not read: add this server to the PVS servers in the site settings")
        else:
            left.remove(host)
        _report_state(ctx, host or name, row)
    for host in left:
        ctx.failed(FARM_SIDE, host, "This server is not in the PVS farm. Check its name in the site settings")


def collect_servers(ctx: Context) -> None:
    entered = unique(ctx.site.get("pvs_servers"))
    if not entered:
        ctx.na(SERVER_CHECKS, FARM, NO_SERVERS)
        return
    _farm_side(ctx, entered)
    collect_server_facts(ctx, entered, (), FACTS)
