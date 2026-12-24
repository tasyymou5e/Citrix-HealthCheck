"""Packs `catalogs`, `groups`, `failures` and `hypervisors`: what the site holds and how it is doing."""

from __future__ import annotations

from typing import Any

from app.context import Context
from app.models import RemoteError
from app.packs import infra_farm as farm
from app.packs.infra_checks import ids

Row = dict[str, Any]
CATALOG_FIELDS = {
    "CAT-01": "AssignedCount",
    "CAT-02": "UnassignedCount",
    "CAT-03": "UsedCount",
    "CAT-04": "AvailableUnassignedCount",
    "CAT-05": "MinimumFunctionalLevel",
    "CAT-06": "AllocationType",
    "CAT-07": "ProvisioningType",
}
MCS_FIELDS = {
    "CAT-09": "MasterImageVM",
    "CAT-10": "MasterImageVMDate",
    "CAT-11": "UseFullDiskCloneProvisioning",
    "CAT-12": "UseWriteBackCache",
}
MCS_CHECKS = ("CAT-08", *MCS_FIELDS, "CAT-13")
GROUP_FIELDS = {
    "DG-02": "TotalDesktops",
    "DG-03": "DesktopsAvailable",
    "DG-04": "DesktopKind",
    "DG-05": "SessionSupport",
    "DG-07": "MinimumFunctionalLevel",
    "DG-10": "Enabled",
}
HYPERVISOR_FIELDS = {
    "HYP-05": "FaultState",
    "HYP-06": "FaultReason",
    "HYP-07": "TimeFaultStateEntered",
    "HYP-08": "FaultStateDuration",
}


def _rows(ctx: Context, checks: tuple[str, ...], none: str, part: str, row: str, **params: Any) -> list[Row]:
    """The rows of one part. When there are none, or they cannot be read, every check is told why."""
    try:
        rows = farm.read(ctx, part, row, **params)
    except RemoteError as err:
        ctx.failed(checks, ctx.site.name, err)
        return []
    if not rows:
        ctx.na(checks, ctx.site.name, none)
    return rows


def _counts(ctx: Context, check: str, entity: str, row: Row, name: str) -> dict[str, int] | None:
    """The machine counts under `name`, or None after reporting why there are none."""
    if row.get(name) is None:
        ctx.failed(check, entity, row.get(f"{name}_error") or "The machines could not be counted")
    return row.get(name)


def _level(ctx: Context, check: str, entity: str, row: Row) -> None:
    if row.get("MinimumFunctionalLevel") is None:
        ctx.failed(check, entity, farm.missing(row, "MinimumFunctionalLevel"))
        return
    versions = _counts(ctx, check, entity, row, "versions")
    if versions is not None:
        ctx.observe(check, entity, {"current": row["MinimumFunctionalLevel"], "versions": versions})


# Catalogs ---------------------------------------------------------------------------------------------------
def _machine_creation(ctx: Context, entity: str, row: Row) -> None:
    if row.get("ProvisioningType") != "MCS":
        ctx.na(MCS_CHECKS, entity, "This catalog does not use Machine Creation Services")
        return
    scheme = row.get("scheme")
    if scheme is None:
        ctx.failed(MCS_CHECKS, entity, row.get("scheme_error") or "The provisioning scheme could not be read")
        return
    ctx.observe("CAT-08", entity, {name: value for name, value in scheme.items() if value is not None})
    for check, name in MCS_FIELDS.items():
        farm.observe(ctx, check, entity, scheme, name)
    farm.observe(ctx, "CAT-13", entity, scheme, "WriteBackCacheMemorySize", blank="")


def collect_catalogs(ctx: Context) -> None:
    rows = farm.named(
        _rows(ctx, ids("CAT"), "The site has no machine catalogs", "catalogs", "catalog"), "Name"
    )
    for name, row in rows:
        for check, prop in CATALOG_FIELDS.items():
            farm.observe(ctx, check, name, row, prop)
        _machine_creation(ctx, name, row)
        _level(ctx, "CAT-14", name, row)
    farm.report_site_name(ctx, "CAT-15", [name for name, _ in rows])


# Delivery groups and tags -----------------------------------------------------------------------------------
def _sessions(ctx: Context, entity: str, row: Row) -> None:
    """The checks that depend on whether a group is shared, and by one user or several at a time."""
    support, kind = row.get("SessionSupport"), row.get("DesktopKind")
    if support == "MultiSession":
        ctx.na("DG-08", entity, "Does not apply to groups that serve several users per machine")
    else:
        farm.observe(ctx, "DG-08", entity, row, "DesktopsInUse")
    if support is None or kind is None:
        ctx.failed("DG-09", entity, farm.missing(row, "DesktopKind" if kind is None else "SessionSupport"))
    elif support == "SingleSession" and kind == "Shared":
        farm.observe(ctx, "DG-09", entity, row, "DesktopsAvailable")
    else:
        ctx.na("DG-09", entity, "Only applies to shared groups with one user per machine")


def _maintenance(ctx: Context, entity: str, row: Row) -> None:
    on = row.get("InMaintenanceMode")
    if on is None:
        ctx.failed("DG-11", entity, farm.missing(row, "InMaintenanceMode"))
    else:
        user = farm.who_changed(ctx, str(row.get("Name"))) if on else None
        ctx.observe("DG-11", entity, {"on": on, "user": user, "message": row.get("message") or ""})
    for check in ("DG-15", "DG-16"):
        counts = _counts(ctx, check, entity, row, "maintenance")
        if counts is None:
            continue
        if row.get("TotalDesktops") is None:
            ctx.failed(check, entity, farm.missing(row, "TotalDesktops"))
            continue
        count = sum(number for state, number in counts.items() if state.casefold() == "true")
        ctx.observe(check, entity, {"in_maintenance": count, "total": row["TotalDesktops"]})


def _machines(ctx: Context, entity: str, row: Row) -> None:
    power = _counts(ctx, "DG-13", entity, row, "power")
    if power is not None:
        ctx.observe("DG-13", entity, power.get("Unknown", 0))
    unused = _counts(ctx, "DG-14", entity, row, "unused")
    if unused is not None:
        ctx.observe("DG-14", entity, sum(unused.values()))


def _tags(ctx: Context) -> None:
    rows = farm.named(_rows(ctx, ids("TAG"), "The site has no tags", "tags", "tag"), "Name")
    for name, row in rows:
        farm.observe(ctx, "TAG-01", name, row, "Name")
        farm.observe(ctx, "TAG-02", name, row, "Description", blank="")
    farm.report_site_name(ctx, "TAG-03", [name for name, _ in rows])


def collect_groups(ctx: Context) -> None:
    none = "The site has no delivery groups"
    rows = farm.named(_rows(ctx, ids("DG"), none, "groups", "group", days=farm.UNUSED_DAYS), "Name")
    for name, row in rows:
        farm.observe(ctx, "DG-01", name, row, "PublishedName", blank="")
        for check, prop in GROUP_FIELDS.items():
            farm.observe(ctx, check, name, row, prop)
        shutdown = {"shutdown": "ShutdownDesktopsAfterUse", "session_support": "SessionSupport"}
        farm.observe_all(ctx, "DG-06", name, row, shutdown)
        farm.observe_all(
            ctx, "DG-12", name, row, {"count": "DesktopsUnregistered", "in_maintenance": "InMaintenanceMode"}
        )
        _sessions(ctx, name, row)
        _maintenance(ctx, name, row)
        _machines(ctx, name, row)
        _level(ctx, "DG-17", name, row)
    farm.report_site_name(ctx, "DG-18", [name for name, _ in rows])
    _tags(ctx)


# Connection failures ----------------------------------------------------------------------------------------
def collect_failures(ctx: Context) -> None:
    try:
        rows = farm.read(ctx, "failures", "failure", hours=farm.FAILURE_HOURS)
    except RemoteError as err:
        ctx.failed(ids("FAIL"), ctx.site.name, err)
        return
    if not rows:
        none = f"No connection failed in the last {farm.FAILURE_HOURS} hours"
        ctx.observe("FAIL-03", ctx.site.name, "None")
        ctx.na([check for check in ids("FAIL") if check != "FAIL-03"], ctx.site.name, none)
        return
    for row in rows:
        row["machine"] = row.get("MachineDNSName") or row.get("MachineName") or "no machine"
        row["user"] = row.get("BrokeringUserName") or row.get("BrokeringUserUPN") or "no user"
    entities = farm.named(rows, "machine", "BrokeringTime", "user")
    for entity, row in entities:
        ctx.observe("FAIL-01", entity, row.get("MachineDNSName") or row.get("MachineName") or "")
        farm.observe(ctx, "FAIL-02", entity, row, "BrokeringTime")
        farm.observe(ctx, "FAIL-03", entity, row, "ConnectionFailureReason")
        farm.observe(ctx, "FAIL-04", entity, row, "BrokeringUserName", blank="")
        farm.observe(ctx, "FAIL-05", entity, row, "BrokeringUserUPN", blank="")
    farm.report_site_name(ctx, "FAIL-06", [entity for entity, _ in entities])


# Host connections -------------------------------------------------------------------------------------------
def collect_hypervisors(ctx: Context) -> None:
    none = "The site has no host connections"
    rows = farm.named(_rows(ctx, ids("HYP"), none, "hypervisors", "hypervisor"), "Name")
    for name, row in rows:
        farm.observe(ctx, "HYP-01", name, row, "Name")
        farm.observe(ctx, "HYP-03", name, row, "IsReady")
        farm.observe(ctx, "HYP-04", name, row, "MachineCount")
        for check, prop in HYPERVISOR_FIELDS.items():
            farm.observe(ctx, check, name, row, prop, blank="")
        state = row.get("State")
        if state is None:
            ctx.failed("HYP-02", name, farm.missing(row, "State"))
            continue
        user = farm.who_changed(ctx, str(row.get("Name"))) if state == "InMaintenanceMode" else None
        ctx.observe("HYP-02", name, {"state": state, "user": user, "message": row.get("message") or ""})
    farm.report_site_name(ctx, "HYP-09", [name for name, _ in rows])
