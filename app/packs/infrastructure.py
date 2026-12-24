"""The infrastructure packs: site, servers, licences, catalogs, groups, failures and host connections."""

from __future__ import annotations

import socket
from typing import Any

from app.context import Context
from app.models import Pack, RemoteError
from app.packs import cloud
from app.packs import infra_farm as farm
from app.packs.infra_checks import CHECKS, ids
from app.packs.infra_licensing import collect_licensing
from app.packs.infra_objects import collect_catalogs, collect_failures, collect_groups, collect_hypervisors
from app.packs.infra_servers import collect_connectors, collect_controllers, collect_storefront
from app.packs.server_facts import addresses, unique

PORTS = (80, 443)
PORT_SECONDS = 5
SITE_FIELDS = {
    "SITE-07": "LicenseServerName",
    "SITE-08": "LicenseServerPort",
    "SITE-09": "LicenseEdition",
    "SITE-10": "LicenseModel",
    "SITE-13": "ConnectionLeasingEnabled",
    "SITE-14": "LocalHostCacheEnabled",
}
FROM_CONTROLLER = (*(f"SITE-{n:02}" for n in (3, 4, 6, 7, 8, 9, 10, 11, 12, 13, 14)),)


def port_open(address: str, port: int) -> bool:
    try:
        with socket.create_connection((address, port), timeout=PORT_SECONDS):
            return True
    except OSError:
        return False


def _ports(ctx: Context, host: str) -> dict[str, bool]:
    address = addresses(host)[0]
    return {str(port): port_open(address, port) for port in PORTS}


def _check_ports(ctx: Context) -> None:
    hosts = unique(ctx.site.get("controllers"))
    if not hosts:
        ctx.failed("SITE-01", ctx.site.name, farm.NO_CONTROLLERS)
    for host, result in ctx.map(lambda host: _ports(ctx, host), hosts):
        if isinstance(result, RemoteError):
            ctx.failed("SITE-01", host, result)
        else:
            ctx.observe("SITE-01", host, result)


def _reading(ctx: Context, check: str, rows: list[dict[str, Any]], key: str) -> None:
    row = next((r for r in rows if r.get("key") == key), {})
    if "error" in row:
        ctx.failed(check, ctx.site.name, row["error"])
    else:
        ctx.observe(check, ctx.site.name, row.get("value"))


def _report_site(ctx: Context) -> None:
    name = ctx.site.name
    try:
        rows = farm.site_rows(ctx)
    except RemoteError as err:
        ctx.failed(FROM_CONTROLLER, name, err)
        return
    site = farm.site(ctx)
    _reading(ctx, "SITE-03", rows, "database")
    _reading(ctx, "SITE-06", rows, "snapins")
    farm.report_site_name(ctx, "SITE-04", [name])
    for check, prop in SITE_FIELDS.items():
        farm.observe(ctx, check, name, site, prop, blank="")
    ctx.observe("SITE-11", name, bool(site.get("LicensingGracePeriodActive")))
    hours = site.get("LicensingGraceHoursLeft")
    ctx.observe("SITE-12", name, "n/a" if hours in (None, "") else hours)


def _report_audit(ctx: Context) -> None:
    try:
        rows = farm.audit(ctx)
    except RemoteError as err:
        ctx.failed("SITE-15", ctx.site.name, err)
        return
    if not rows:
        none = f"No maintenance mode change in the last {farm.AUDIT_DAYS} days"
        ctx.na("SITE-15", ctx.site.name, none)
    for entity, row in farm.named(rows, "target", "property", "started"):
        ctx.observe("SITE-15", entity, {key: value for key, value in row.items() if key != "row"})


def collect_site(ctx: Context) -> None:
    _check_ports(ctx)
    _report_site(ctx)
    _report_audit(ctx)


PACKS = [
    Pack(
        "site",
        "Site",
        "Checks that the controllers answer, and shows the site's settings and maintenance mode changes.",
        ids("SITE"),
        collect_site,
        collect_cloud=cloud.collect_site,
    ),
    Pack(
        "controllers",
        "Delivery Controllers",
        "Checks each controller's state, load, memory, disks and sensor.",
        ids("DDC"),
        collect_controllers,
    ),
    Pack(
        "connectors",
        "Cloud Connectors",
        "Checks each cloud connector's services, load, memory, disks and sensor.",
        ids("CC"),
        collect_connectors,
        collect_cloud=cloud.collect_connectors,
    ),
    Pack(
        "storefront",
        "StoreFront",
        "Checks each StoreFront server's services, load, memory, disks and sensor.",
        ids("SF"),
        collect_storefront,
        collect_cloud=cloud.collect_storefront,
    ),
    Pack(
        "licensing",
        "Licensing",
        "Checks how many licences are left, when they expire and whether activation works.",
        ids("LIC"),
        collect_licensing,
    ),
    Pack(
        "catalogs",
        "Machine catalogs",
        "Checks unused machines, the age of master images and functional levels.",
        ids("CAT"),
        collect_catalogs,
        collect_cloud=cloud.collect_catalogs,
    ),
    Pack(
        "groups",
        "Delivery groups",
        "Checks free, unregistered and unused machines and maintenance mode, and lists tags.",
        ids("DG", "TAG"),
        collect_groups,
        collect_cloud=cloud.collect_groups,
    ),
    Pack(
        "failures",
        "Connection failures",
        "Lists every failed connection of the last 12 hours.",
        ids("FAIL"),
        collect_failures,
        collect_cloud=cloud.collect_failures,
    ),
    Pack(
        "hypervisors",
        "Host connections",
        "Checks that the connections to hypervisors and clouds are on, ready and free of faults.",
        ids("HYP"),
        collect_hypervisors,
        collect_cloud=cloud.collect_hypervisors,
    ),
]
__all__ = ["CHECKS", "PACKS"]
