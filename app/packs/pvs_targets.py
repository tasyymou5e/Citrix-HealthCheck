"""Reads PVS target devices: what the farm knows about them, a ping, and readings on each active target."""

from __future__ import annotations

import re
from collections import Counter
from itertools import batched
from typing import Any

from app.context import Context
from app.models import RemoteError
from app.packs.pvs_farm import FARM, NO_SERVERS, connect, keyed, read, report

ALL_CHECKS = tuple(f"PVT-{n:02}" for n in range(1, 22))
DEVICE_CHECKS = ALL_CHECKS[:-1]  # PVT-21 is per collection
ACTIVE_ONLY = ("PVT-04", "PVT-05", "PVT-07", "PVT-08", "PVT-09", "PVT-20")
# Read on the target itself.
HOST_READINGS = {
    "PVT-06": "wmi_vdisk",
    "PVT-10": "boot_seconds",
    "PVT-11": "software_version",
    "PVT-12": "cache_volume_bytes",
    "PVT-13": "personality",
    "PVT-14": "cache_type",
}
# Which reading each check uses, for the write cache types it covers. 12 is the async form of 9.
CACHE_READINGS = {
    "PVT-15": ("disk_cache_bytes", (4,)),
    "PVT-16": ("overflow_bytes", (9, 12)),
    "PVT-17": ("nonpaged_bytes", (9, 12)),
    "PVT-18": ("nonpaged_bytes", (3,)),
    "PVT-19": ("disk_name", (4, 9, 12)),
}
HOST_CHECKS = (*HOST_READINGS, *CACHE_READINGS)
COLLECTIONS_DEFAULT = ["every"]
CACHE_DRIVE_DEFAULT = "D"
PING_BATCH = 200
STATUS_PATTERN = re.compile(r"^\s*(\d+)\s*(?:,\s*(\d+)\s*)?$")


def parse_status(text: str) -> dict[str, int | None]:
    """PVS reports "retries" or "retries,percent of the RAM cache used"."""
    found = STATUS_PATTERN.match(text)
    if not found:
        raise ValueError(f"PVS returned an unexpected status: {text[:40]}")
    percent = found.group(2)
    return {"retries": int(found.group(1)), "ram_cache_percent": None if percent is None else int(percent)}


def is_active(device: dict[str, Any]) -> bool:
    active = device.get("active")
    # Empty status means not active. A status that is missing altogether proves nothing, so the target is tried.
    return active if isinstance(active, bool) else device.get("status") != ""


def _wanted_collections(ctx: Context) -> set[str]:
    chosen = ctx.threshold("pvs_collections", COLLECTIONS_DEFAULT)
    names = chosen.split(",") if isinstance(chosen, str) else chosen
    return {str(name).strip().casefold() for name in names if str(name).strip()} or {"every"}


def _choose(ctx: Context, devices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Apply the collection filter and report what it did."""
    wanted = _wanted_collections(ctx)
    counts = Counter((str(d.get("site")), str(d.get("collection"))) for d in devices)

    def included(collection: str) -> bool:
        return "every" in wanted or collection.casefold() in wanted

    for (site, collection), count in counts.items():
        value = {"included": included(collection), "devices": count}
        ctx.observe("PVT-21", f"{site}|{collection}", value)
    return [d for d in devices if included(str(d.get("collection")))]


def _name_entities(devices: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Device name, with the MAC address added only where a name is used twice."""
    seen = Counter(str(d.get("name")).casefold() for d in devices)
    return {
        str(d.get("name"))
        if seen[str(d.get("name")).casefold()] == 1
        else f"{d.get('name')}|{d.get('mac')}": d
        for d in devices
    }


def _host(device: dict[str, Any]) -> str:
    name, domain = str(device.get("name")), device.get("domain")
    return f"{name}.{domain}" if domain and "." not in name else name


def _report_farm_facts(
    ctx: Context, entity: str, device: dict[str, Any], types: dict[str, Any], site_errors: dict[str, str]
) -> None:
    ctx.observe("PVT-01", entity, device.get("name"))
    ctx.observe("PVT-02", entity, device.get("collection"))
    if not is_active(device):
        ctx.na(ACTIVE_ONLY, entity, "The target device is not active")
        return
    _report_status(ctx, entity, device.get("status"))
    ctx.observe("PVT-07", entity, device.get("disk_file"))
    ctx.observe("PVT-08", entity, device.get("disk_version"))
    ctx.observe("PVT-09", entity, device.get("server"))
    disk_id = device.get("disk_id")
    if disk_id in types:
        ctx.observe("PVT-20", entity, types[disk_id])
    else:
        fallback = "PVS did not list the vDisk this target uses"
        ctx.failed("PVT-20", entity, site_errors.get(str(device.get("site")), fallback))


def _report_status(ctx: Context, entity: str, status: str | None) -> None:
    checks = ("PVT-04", "PVT-05")
    if status is None:
        ctx.failed(checks, entity, "PVS returned no status")
    elif not status.strip():
        ctx.na(checks, entity, "The target device is not active")
    else:
        try:
            parsed = parse_status(status)
        except ValueError as err:
            ctx.failed(checks, entity, err)
            return
        ctx.observe("PVT-04", entity, parsed["retries"])
        ctx.observe("PVT-05", entity, parsed)


def _ping(ctx: Context, devices: dict[str, dict[str, Any]]) -> None:
    targets: dict[str, str] = {}
    for entity, device in devices.items():
        if device.get("template") is True:
            ctx.na("PVT-03", entity, "This device is a template")
        else:
            targets[entity] = _host(device)
    server = str(connect(ctx).host)
    for group in batched(targets.items(), PING_BATCH):
        ctx.check_cancelled()
        try:
            rows = keyed(ctx.ps.run(server, "pvs_ping", {"names": [h for _, h in group]}, timeout=300))
        except RemoteError as err:
            for entity, _ in group:
                ctx.failed("PVT-03", entity, f"The ping from {server} could not be run: {err}")
            continue
        for entity, host in group:
            report(ctx, "PVT-03", entity, rows.get(host))


def report_host(ctx: Context, entity: str, rows: list[dict[str, Any]]) -> None:
    """Turn one target's readings into observations. A reading for another cache type does not apply."""
    readings = keyed(rows)
    for check, key in HOST_READINGS.items():
        report(ctx, check, entity, readings.get(key))
    kind = readings.get("cache_type", {})
    cache_type = kind.get("value")
    for check, (key, types) in CACHE_READINGS.items():
        if cache_type is None:
            why = kind.get("error", "The server returned no value")
            ctx.failed(check, entity, f"The write cache type is not known: {why}")
        elif cache_type in types:
            report(ctx, check, entity, readings.get(key))
        else:
            ctx.na(check, entity, f"Does not apply to write cache type {cache_type}")


def _read_hosts(ctx: Context, devices: dict[str, dict[str, Any]]) -> None:
    active: list[str] = []
    for entity, device in devices.items():
        if device.get("template") is True:
            ctx.na(HOST_CHECKS, entity, "This device is a template")
        elif not is_active(device):
            ctx.na(HOST_CHECKS, entity, "The target device is not active")
        else:
            active.append(entity)
    limit = int(ctx.site.get("max_machines"))
    for entity in active[limit:]:
        ctx.failed(HOST_CHECKS, entity, f"Not read: this site stops after {limit} machines")
    drive = str(ctx.threshold("pvs_target_cache_drive", CACHE_DRIVE_DEFAULT)).strip().rstrip(":\\")

    def one(entity: str) -> None:
        host = _host(devices[entity])
        ctx.progress(f"Reading target device {host}")
        try:
            report_host(ctx, entity, ctx.ps.run(host, "pvs_target", {"drive": drive}))
        except RemoteError as err:
            ctx.failed(HOST_CHECKS, entity, err)

    ctx.map(one, active[:limit])


def collect_targets(ctx: Context) -> None:
    if not ctx.site.get("pvs_servers"):
        ctx.na(ALL_CHECKS, FARM, NO_SERVERS)
        return
    try:
        rows = read(ctx, "devices", timeout=600)
    except RemoteError as err:
        ctx.failed(ALL_CHECKS, FARM, err)
        return
    found = [r for r in rows if r.get("row") == "device"]
    if not found:
        ctx.na(ALL_CHECKS, FARM, "The farm has no target devices")
        return
    chosen = _choose(ctx, found)
    if not chosen:
        ctx.na(DEVICE_CHECKS, FARM, "No target device is in the chosen collections")
        return
    types = {r["id"]: r.get("type") for r in rows if r.get("row") == "disk_type"}
    site_errors = {r["site"]: r["error"] for r in rows if r.get("row") == "site_error"}
    devices = _name_entities(chosen)
    for entity, device in devices.items():
        _report_farm_facts(ctx, entity, device, types, site_errors)
    _ping(ctx, devices)
    _read_hosts(ctx, devices)
