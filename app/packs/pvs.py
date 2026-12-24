"""Citrix Provisioning (PVS) checks: the farm, its servers, its vDisks and its target devices."""

from __future__ import annotations

from typing import Any

from app.judge import high, info, low
from app.models import Check, Judge, Pack
from app.packs import pvs_rules as rules
from app.packs.pvs_farm import DISK_CHECKS, FARM_FIELDS, collect_farm, collect_vdisks
from app.packs.pvs_servers import SERVER_CHECKS, collect_servers
from app.packs.pvs_targets import ALL_CHECKS as TARGET_CHECKS
from app.packs.pvs_targets import CACHE_DRIVE_DEFAULT, COLLECTIONS_DEFAULT, collect_targets

BOTH = frozenset({"onprem", "cloud"})
CACHE_LIMITS = {
    "pvs_target_cache_max_gb": 10,
    "pvs_target_cache_warning_percent": 50,
    "pvs_target_cache_error_percent": 80,
    "pvs_target_cache_drive": CACHE_DRIVE_DEFAULT,
}
CACHE_TYPE_DOC = (
    "int, the PVS WriteCacheType number: 0 private, 1 server disk, 3 device RAM, 4 device hard disk, "
    "7 server disk persistent, 8 device hard disk persistent, 9 device RAM with overflow to disk, "
    "10, 11 and 12 the async forms of 0, 7 and 9"
)
SERVICE_DOC = (
    'str, the Windows service state such as "Running" or "Stopped", or "Not installed". '
    "A service that cannot be read is a failed reading. Entity: PVS server name"
)
TARGET = "Entity: device name, or name|MAC address where a name is used twice"
DISK = "Entity: site|store|vDisk"
VERSION = "Entity: site|store|vDisk|version number"


def check(
    check_id: str, title: str, judge: Judge, doc: str, unit: str = "", limits: dict[str, Any] | None = None
) -> Check:
    return Check(check_id, title, BOTH, judge, unit, doc, limits or {}, needs_pvs=True)


FARM_CHECKS = (
    check("PVF-01", "Farm name", rules.text_or_not_set, 'str. Entity: "PVS farm"'),
    check("PVF-02", "Database server", rules.text_or_not_set, 'str. Entity: "PVS farm"'),
    check("PVF-03", "Database name", rules.text_or_not_set, 'str. Entity: "PVS farm"'),
    check("PVF-04", "Offline database support", info(), 'bool, true when it is on. Entity: "PVS farm"'),
    check("PVF-05", "License server", rules.text_or_not_set, 'str, "" when not set. Entity: "PVS farm"'),
    check(
        "OUT-03",
        "PVS PowerShell snap-in available",
        rules.snapin,
        'dict {"available_on": [server names], "missing_on": [server names]}. Entity: "PVS farm"',
    ),
)
PVS_SERVER_CHECKS = (
    check("PVS-01", "PVS server", info(), "str, the server name in PVS. Entity: PVS server name"),
    check(
        "PVS-02",
        "Ping",
        rules.ping,
        'str, "Success" or the reason there was no reply, such as "TimedOut". Entity: PVS server name',
    ),
    check("PVS-03", "SOAP service", rules.service, SERVICE_DOC),
    check("PVS-04", "Stream service", rules.service, SERVICE_DOC),
    check("PVS-05", "TFTP service", rules.service, SERVICE_DOC),
    check(
        "PVS-06",
        "Average CPU",
        rules.rounded(high("pvs_server_cpu_warning_percent", 75, "pvs_server_cpu_error_percent", 85, "%")),
        "number, percent, average of 5 samples 1 second apart. Entity: PVS server name",
        "%",
        {"pvs_server_cpu_warning_percent": 75, "pvs_server_cpu_error_percent": 85},
    ),
    check(
        "PVS-07",
        "Memory used",
        high("pvs_server_memory_warning_percent", 75, "pvs_server_memory_error_percent", 85, "%"),
        "number, percent of physical memory in use. Entity: PVS server name",
        "%",
        {"pvs_server_memory_warning_percent": 75, "pvs_server_memory_error_percent": 85},
    ),
    check(
        "PVS-08",
        "Free disk space",
        low("pvs_server_disk_free_warning_percent", 15, "pvs_server_disk_free_error_percent", 5, "%"),
        "number, percent free. Entity: PVS server name|drive, such as pvs1|D:",
        "%",
        {"pvs_server_disk_free_warning_percent": 15, "pvs_server_disk_free_error_percent": 5},
    ),
    check(
        "PVS-09",
        "Active in the farm",
        rules.server_active,
        "int, the PVS server status: 0 down, 1 up, 2 not known to PVS. Entity: PVS server name",
    ),
    check(
        "PVS-10",
        "Devices served",
        rules.server_devices,
        "int, number of target devices on the server. Entity: PVS server name",
        "",
        {"pvs_server_min_devices": 1},
    ),
)
VDISK_CHECKS = (
    check("PVD-01", "vDisk", info(), f"str, the vDisk name. {DISK}"),
    check("PVD-02", "Site", info(), f"str, the PVS site name. {DISK}"),
    check("PVD-03", "Store", info(), f"str, the store name. {DISK}"),
    check("PVD-04", "vDisk file", info(), f"str, the file name of this version. {VERSION}"),
    check(
        "PVD-05",
        "Devices on this version",
        rules.count("device"),
        f"int, number of target devices. {VERSION}",
    ),
    check("PVD-06", "Version created", info(), f"str, the date as PVS gives it. {VERSION}"),
    check(
        "PVD-07",
        "Replication",
        rules.replication,
        'list, one {"version": int, "good": bool or null} for every version of the vDisk; good is '
        f"GoodInventoryStatus. {DISK}",
    ),
    check("PVD-08", "Write cache type", rules.configured_cache, f"{CACHE_TYPE_DOC}. {DISK}"),
    check(
        "PVD-09",
        "Load balancing",
        rules.load_balancing,
        "int, SubnetAffinity: 0 none, 1 best effort, 2 fixed. Not applicable when the vDisk is tied to one "
        f"server. {DISK}",
    ),
    check(
        "PVD-10",
        "Tied to one server",
        rules.fixed_server,
        f'str, the server the vDisk is tied to, "" when there is none. {DISK}',
    ),
)
PVS_TARGET_CHECKS = (
    check("PVT-01", "Target device", info(), f"str, the device name. {TARGET}"),
    check("PVT-02", "Device collection", info(), f"str, the collection name. {TARGET}"),
    check(
        "PVT-03",
        "Ping",
        rules.ping,
        f'str, "Success" or the reason there was no reply, such as "TimedOut". {TARGET}',
    ),
    check(
        "PVT-04",
        "Retries",
        rules.retries,
        f"int, the number before the comma in the PVS device status. {TARGET}",
        "",
        {"pvs_retries_warning_above": 100, "pvs_retries_error_above": 1000},
    ),
    check(
        "PVT-05",
        "Retries and RAM cache use",
        info(rules.retry_text),
        'dict {"retries": int, "ram_cache_percent": int or null}, the numbers before and after the comma in '
        f"the PVS device status. {TARGET}",
    ),
    check("PVT-06", "vDisk seen by the target", info(), f"str, VDisk_Name from the target's WMI. {TARGET}"),
    check("PVT-07", "vDisk file set in PVS", info(), f"str, DiskFileName from the farm. {TARGET}"),
    check("PVT-08", "vDisk version", info(), f"int, DiskVersion from the farm. {TARGET}"),
    check("PVT-09", "PVS server in use", info(), f"str, the server the target is connected to. {TARGET}"),
    check("PVT-10", "Boot time", info(lambda v: f"{v} sec"), f"int, seconds the boot took. {TARGET}", "sec"),
    check("PVT-11", "PVS target software version", info(), f"str. {TARGET}"),
    check(
        "PVT-12",
        "Write cache volume size",
        rules.size(rules.MB, "MB"),
        f"int, bytes (PVS reports MB; multiply by 1048576). {TARGET}",
        "bytes",
    ),
    check(
        "PVT-13",
        "Personality.ini readable",
        rules.readable,
        f"bool, true when the file was read. A missing file is a failed reading. {TARGET}",
    ),
    check("PVT-14", "Write cache type in use", rules.cache_in_use, f"{CACHE_TYPE_DOC}. {TARGET}"),
    check(
        "PVT-15",
        "Cache file size, device hard disk",
        rules.cache_file,
        f"int, bytes of .vdiskcache. Only for write cache type 4. A missing file is a failed reading. {TARGET}",
        "bytes",
        CACHE_LIMITS,
    ),
    check(
        "PVT-16",
        "Overflow file size, device RAM with overflow",
        rules.cache_file,
        f"int, bytes of vdiskdif.vhdx. Only for types 9 and 12. A missing file is a failed reading. {TARGET}",
        "bytes",
        CACHE_LIMITS,
    ),
    check(
        "PVT-17",
        "RAM cache use, device RAM with overflow",
        rules.size(rules.MB, "MB", " of nonpaged memory"),
        f"int, bytes of nonpaged memory. Only for write cache types 9 and 12. {TARGET}",
        "bytes",
    ),
    check(
        "PVT-18",
        "RAM cache use, device RAM",
        rules.size(rules.MB, "MB", " of nonpaged memory"),
        f"int, bytes of nonpaged memory. Only for write cache type 3. {TARGET}",
        "bytes",
    ),
    check(
        "PVT-19",
        "Default vDisk in use",
        rules.default_image,
        f"str, DiskName from Personality.ini. Only for write cache types 4, 9 and 12. {TARGET}",
        "",
        {"pvs_default_vdisk": ""},
    ),
    check(
        "PVT-20",
        "Write cache type set in PVS",
        info(lambda v: rules.cache_label(v)),
        f"{CACHE_TYPE_DOC}, from the vDisk the target uses. {TARGET}",
    ),
    check(
        "PVT-21",
        "Collection filter",
        rules.collection,
        'dict {"included": bool, "devices": int}. Entity: site|collection',
        "",
        {"pvs_collections": COLLECTIONS_DEFAULT},
    ),
)
CHECKS: tuple[Check, ...] = (*FARM_CHECKS, *PVS_SERVER_CHECKS, *VDISK_CHECKS, *PVS_TARGET_CHECKS)

PACKS: tuple[Pack, ...] = (
    Pack(
        "pvs-farm",
        "PVS farm",
        "The Citrix Provisioning farm, its database and its license server.",
        (*FARM_FIELDS, "OUT-03"),
        collect_farm,
        needs_pvs=True,
    ),
    Pack(
        "pvs-servers",
        "PVS servers",
        "Services, load, disk space and device count on each Citrix Provisioning server.",
        SERVER_CHECKS,
        collect_servers,
        needs_pvs=True,
    ),
    Pack(
        "pvs-vdisks",
        "PVS vDisks",
        "Versions, replication, write cache and load balancing of each vDisk.",
        DISK_CHECKS,
        collect_vdisks,
        needs_pvs=True,
    ),
    Pack(
        "pvs-targets",
        "PVS target devices",
        "Retries, vDisk and write cache use of each target device.",
        TARGET_CHECKS,
        collect_targets,
        needs_pvs=True,
    ),
)
