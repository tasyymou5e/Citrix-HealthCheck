"""Reads the PVS farm through one PVS server, and reports the farm, vDisk and snap-in checks."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from app.context import Context
from app.models import RemoteError

FARM = "PVS farm"  # entity for anything that belongs to the whole farm
NO_SERVERS = "No PVS servers are set for this site"
FARM_FIELDS = {
    "PVF-01": "FarmName",
    "PVF-02": "DatabaseServerName",
    "PVF-03": "DatabaseName",
    "PVF-04": "OfflineDatabaseSupportEnabled",
    "PVF-05": "LicenseServer",
}
DISK_CHECKS = tuple(f"PVD-{n:02}" for n in range(1, 11))
VERSION_CHECKS = {"PVD-04": "file", "PVD-05": "device_count", "PVD-06": "created"}


@dataclass
class Farm:
    """The PVS server that answered for the farm, and what went wrong on the ones that did not."""

    host: str | None = None
    fields: dict[str, dict[str, Any]] = field(default_factory=dict)
    snapin_on: list[str] = field(default_factory=list)
    failures: dict[str, RemoteError] = field(default_factory=dict)

    def reason(self) -> str:
        return "; ".join(f"{host}: {err}" for host, err in self.failures.items())


def keyed(rows: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {row["key"]: row for row in rows if "key" in row}


def report(ctx: Context, check: str, entity: str, reading: dict[str, Any] | None) -> None:
    """Report one {key, value} or {key, error} reading from a script."""
    if reading is None:
        ctx.failed(check, entity, "The server returned no value")
    elif "error" in reading:
        ctx.failed(check, entity, reading["error"])
    else:
        ctx.observe(check, entity, reading.get("value"))


def _find_farm(ctx: Context) -> Farm:
    farm = Farm()
    for host in ctx.site.get("pvs_servers"):
        ctx.progress(f"Reading the PVS farm through {host}")
        try:
            rows = keyed(ctx.ps.run(host, "pvs_farm", {"read": "farm"}, timeout=120))
            if "snapin" in rows:
                farm.snapin_on.append(host)
            if "farm" in rows:
                raise RemoteError("script", rows["farm"]["error"])
        except RemoteError as err:
            farm.failures[host] = err
            if err.kind == "auth":
                break  # trying the same password elsewhere could lock the account
        else:
            farm.host, farm.fields = host, rows
            break
    return farm


def connect(ctx: Context) -> Farm:
    return ctx.cached("pvs-farm", lambda: _find_farm(ctx))


def read(ctx: Context, part: str, timeout: int = 300) -> list[dict[str, Any]]:
    """One part of the farm: servers, vdisks or devices. Raises RemoteError when no server could answer."""
    farm = connect(ctx)
    if farm.host is None:
        kind = next((e.kind for e in farm.failures.values()), "unreachable")
        raise RemoteError(kind, farm.reason())
    return ctx.ps.run(farm.host, "pvs_farm", {"read": part}, timeout=timeout)


def collect_farm(ctx: Context) -> None:
    if not ctx.site.get("pvs_servers"):
        ctx.na([*FARM_FIELDS, "OUT-03"], FARM, NO_SERVERS)
        return
    farm = connect(ctx)
    for check, name in FARM_FIELDS.items():
        if farm.host is None:
            ctx.failed(check, FARM, farm.reason())
        else:
            report(ctx, check, FARM, farm.fields.get(name))
    missing = [host for host, err in farm.failures.items() if err.kind == "missing_tool"]
    if farm.snapin_on or missing:
        ctx.observe("OUT-03", FARM, {"available_on": farm.snapin_on, "missing_on": missing})
    else:
        ctx.failed("OUT-03", FARM, farm.reason())


def _report_versions(ctx: Context, entity: str, disk: dict[str, Any]) -> None:
    versions = disk.get("versions")
    if not versions:
        reason = disk.get("versions_error") or "PVS returned no versions for this vDisk"
        ctx.failed([*VERSION_CHECKS, "PVD-07"], entity, reason)
        return
    for one in versions:
        for check, name in VERSION_CHECKS.items():
            ctx.observe(check, f"{entity}|{one.get('version')}", one.get(name))
    states = [{"version": one.get("version"), "good": one.get("good")} for one in versions]
    ctx.observe("PVD-07", entity, states)


def _report_disk(ctx: Context, disk: dict[str, Any]) -> None:
    entity = "|".join(str(disk.get(part)) for part in ("site", "store", "name"))
    server = disk.get("server")
    ctx.observe("PVD-01", entity, disk.get("name"))
    ctx.observe("PVD-02", entity, disk.get("site"))
    ctx.observe("PVD-03", entity, disk.get("store"))
    ctx.observe("PVD-08", entity, disk.get("write_cache_type"))
    ctx.observe("PVD-10", entity, server)
    if server is None:
        ctx.failed("PVD-09", entity, "PVS did not say whether this vDisk is tied to one server")
    elif server:
        ctx.na("PVD-09", entity, f"Load balancing is off: the vDisk is tied to {server}")
    else:
        ctx.observe("PVD-09", entity, disk.get("subnet_affinity"))
    _report_versions(ctx, entity, disk)


def collect_vdisks(ctx: Context) -> None:
    if not ctx.site.get("pvs_servers"):
        ctx.na(DISK_CHECKS, FARM, NO_SERVERS)
        return
    try:
        rows = read(ctx, "vdisks")
    except RemoteError as err:
        ctx.failed(DISK_CHECKS, FARM, err)
        return
    for row in rows:
        if row.get("row") == "vdisk":
            _report_disk(ctx, row)
        elif row.get("row") == "site_error":
            ctx.failed(DISK_CHECKS, f"Site {row['site']}", row["error"])
    if not rows:
        ctx.na(DISK_CHECKS, FARM, "The farm has no vDisks")
