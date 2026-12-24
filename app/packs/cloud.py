"""Citrix Cloud: reads the site from the DaaS REST API, as the same rows that a controller gives.

The collectors of the infrastructure and machines packs then report those rows, so every check gets the same
kind of value on both kinds of site.
"""

from __future__ import annotations

import dataclasses
import json
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

from app.connect.cloud import CloudClient
from app.context import Context
from app.models import RemoteError
from app.packs import infra_farm as farm
from app.packs import infra_objects, infra_servers, machines_inventory, monitor_sources
from app.packs.infra_checks import CHECKS

Row = dict[str, Any]
API = "/cvad/manage"
LIMIT = 1000  # the most rows Citrix allows in one page
SOURCE = "Citrix Cloud"
MAINTENANCE_NAMES = ("maintenancemode", "inmaintenancemode")
US_TIMES = ("%m/%d/%Y %I:%M:%S %p", "%m/%d/%Y %H:%M:%S")
NOT_REPORTED = {
    "SITE-06": "Citrix runs the controllers of a cloud site, so there are no snap-ins to check",
    "SITE-07": "Citrix runs the licence server of a cloud site and does not report its name",
    "SITE-08": "Citrix runs the licence server of a cloud site and does not report its port",
    "SITE-09": "Citrix Cloud did not report a licence edition",
    "SITE-10": "Citrix Cloud did not report a licence model",
    "SITE-11": "Citrix Cloud does not report a licence grace period",
    "SITE-12": "Citrix Cloud does not report a licence grace period",
    "SITE-13": "Citrix Cloud did not report connection leasing",
    "SITE-14": "Citrix Cloud does not report the local host cache setting",
    "HYP-03": "Citrix Cloud does not report whether a host connection is ready",
}
SITE_FIELDS = {
    "SITE-07": "LicenseServerName",
    "SITE-08": "LicenseServerPort",
    "SITE-09": "ProductEdition",
    "SITE-10": "LicensingModel",
    "SITE-11": "LicensingGracePeriodActive",
    "SITE-12": "LicensingGraceHoursLeft",
    "SITE-13": "ConnectionLeasingEnabled",
}
SITE_CHECKS = tuple(c.id for c in CHECKS if c.id.startswith("SITE-") and "cloud" in c.kinds)
AUDIT_CHECK = "SITE-15"
NOT_SENT = "This version of Citrix does not report"  # how infra_farm.missing starts


# Reading ---------------------------------------------------------------------
def client(ctx: Context) -> CloudClient:
    """One client for the whole run, so there is one sign-in."""

    def make() -> CloudClient:
        if ctx.cloud is None:
            raise RemoteError("protocol", "Enter the Citrix Cloud client ID and secret for these checks")
        return CloudClient(ctx.site, ctx.cloud, check_cancelled=ctx.check_cancelled)

    return ctx.cached("cloud:client", make)


def _list(ctx: Context, name: str, what: str, query: str = f"?limit={LIMIT}") -> list[Row]:
    def run() -> list[Row]:
        ctx.progress(f"Reading {what} from {SOURCE}")
        return list(client(ctx).get(f"{API}/{name}{query}"))

    return ctx.cached(f"cloud:{name}", run)


def _one(ctx: Context, path: str) -> Row:
    return next(client(ctx).get(f"{API}/{path}"), {})


def _details(ctx: Context, name: str, rows: list[Row]) -> list[tuple[Row, Row | RemoteError]]:
    """Each row of a list with its own page, in the order of the list."""
    found = ctx.map(lambda i: _one(ctx, f"{name}/{quote(str(rows[i].get('Id')), safe='')}"), range(len(rows)))
    return [(rows[i], detail) for i, detail in sorted(found, key=lambda pair: pair[0])]


def _machines(ctx: Context) -> list[Row]:
    return _list(ctx, "Machines", "machines")


def _site(ctx: Context) -> Row:
    def run() -> Row:
        return _one(ctx, f"Sites/{quote(client(ctx).site_id(), safe='')}")

    return ctx.cached("cloud:site", run)


def site_name(ctx: Context) -> str:
    name = _site(ctx).get("Name")
    if not name:
        raise RemoteError("protocol", "Citrix Cloud returned no site name")
    return str(name)


# Values ----------------------------------------------------------------------
def _part(row: Any, *names: str) -> Row:
    """The object at row[a][b], or {} when any step is empty."""
    for name in names:
        row = row.get(name) if isinstance(row, dict) else None
    return row if isinstance(row, dict) else {}


def _time(value: Any) -> str | None:
    """UTC ISO text, or None when the text is not a time. Citrix also sends US dates, in UTC."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        found = datetime.fromisoformat(text)
    except ValueError:
        found = next(filter(None, (_us_time(text, form) for form in US_TIMES)), None)
    if found is None or found.year < 1900:
        return None
    found = found if found.tzinfo else found.replace(tzinfo=UTC)
    return found.astimezone(UTC).isoformat()


def _us_time(text: str, form: str) -> datetime | None:
    try:
        return datetime.strptime(text, form).replace(tzinfo=UTC)
    except ValueError:
        return None


def _put(row: Row, name: str, source: Row, key: str, change: Callable[[Any], Any] = lambda v: v) -> None:
    """Copies one field. A field Citrix did not send is left out, and an empty one stays empty."""
    if key in source:
        value = source[key]
        row[name] = None if value is None else change(value)


def _put_time(row: Row, name: str, source: Row, key: str) -> None:
    """Copies a time, from the clearer Formatted field when there is one. An unreadable time is left out.

    The year 1 is how .NET writes "never".
    """
    values = [source[k] for k in (f"Formatted{key}", key) if k in source]
    if not values:
        return
    found = next(filter(None, map(_time, values)), None)
    if found or not any(values) or all(str(value).startswith("0001-") for value in values if value):
        row[name] = found


def _message(row: Row) -> str:
    for item in row.get("Metadata") or []:
        if isinstance(item, dict) and item.get("Name") == "MaintenanceModeMessage":
            return str(item.get("Value") or "")
    return ""


def _user(user: Any) -> str | None:
    """DOMAIN\\name when Citrix knows it, else the best name there is."""
    names = ("SamName", "PrincipalName", "DisplayName", "Name")
    return next((str(user[n]) for n in names if user.get(n)), None) if isinstance(user, dict) else None


# Site ------------------------------------------------------------------------
def collect_site(ctx: Context) -> None:
    name = ctx.site.name
    checks = [check for check in SITE_CHECKS if check != AUDIT_CHECK]
    try:
        client(ctx).sign_in()
    except RemoteError as err:
        ctx.failed(SITE_CHECKS, name, err)
        return
    ctx.observe("SITE-02", name, "Signed in")
    checks.remove("SITE-02")
    try:
        site = _site(ctx)
    except RemoteError as err:
        ctx.failed(checks, name, err)
    else:
        _report_site(ctx, site)
    _report_changes(ctx)


def _report_site(ctx: Context, site: Row) -> None:
    name = ctx.site.name
    farm.report_site_name(ctx, "SITE-04", [name], site_name)
    if site.get("ProductVersion"):
        # Citrix names no separate external version, so none is made up.
        ctx.observe("SITE-05", name, {"internal": str(site["ProductVersion"])})
    else:
        ctx.failed("SITE-05", name, "Citrix Cloud returned no product version")
    for check in ("SITE-06", "SITE-14"):
        ctx.na(check, name, NOT_REPORTED[check])
    for check, field in SITE_FIELDS.items():
        if site.get(field) in (None, ""):
            ctx.na(check, name, NOT_REPORTED[check])
        else:
            ctx.observe(check, name, site[field])


def _report_changes(ctx: Context) -> None:
    name = ctx.site.name
    try:
        rows = _changes(ctx)
    except RemoteError as err:
        ctx.failed(AUDIT_CHECK, name, err)
        return
    if not rows:
        none = f"The Citrix log names no maintenance mode change in the last {farm.AUDIT_DAYS} days"
        ctx.na(AUDIT_CHECK, name, none)
    for entity, row in farm.named(rows, "target", "property", "started"):
        ctx.observe(AUDIT_CHECK, entity, {key: value for key, value in row.items() if key != "row"})


# Maintenance mode log --------------------------------------------------------
def _changes(ctx: Context, days: int = farm.AUDIT_DAYS) -> list[Row]:
    """Oldest first. A change without a time is kept, as it is in the log for the days asked."""
    since = (datetime.now(UTC) - timedelta(days=days)).isoformat()
    found = ctx.cached("cloud:changes", lambda: _read_changes(ctx))
    return [row for row in found if not row["started"] or row["started"] >= since]


def _log_days(ctx: Context) -> int:
    return int(ctx.threshold("vda_maintenance_log_days", 30))


def _read_changes(ctx: Context) -> list[Row]:
    query = f"?days={max(farm.AUDIT_DAYS, _log_days(ctx))}&limit={LIMIT}"
    operations = _list(ctx, "ConfigLog/Operations", "the change log", query)
    ids = [str(o["Id"]) for o in operations if o.get("Id") and _names_maintenance(o)]
    changes: list[Row] = []

    def read(operation: str) -> list[Row]:
        path = f"{API}/ConfigLog/Operations/{quote(operation, safe='')}/LowLevelOperations"
        return list(client(ctx).get(path))

    for _, found in ctx.map(read, ids):
        if isinstance(found, RemoteError):
            raise found
        for entry in found:
            changes += _change_rows(entry)
    return sorted(changes, key=lambda row: (row["started"], row["target"]))


def _names_maintenance(operation: Row) -> bool:
    """The log has too many operations to open each one, so only those that speak of it are opened."""
    told = [operation.get("Text"), operation.get("Parameters")]
    return "maintenance" in json.dumps(told, default=str).casefold()


def _change_rows(entry: Row) -> list[Row]:
    if entry.get("IsSuccessful") is False:
        return []
    times: Row = {}
    _put_time(times, "started", entry, "StartTime")
    _put_time(times, "ended", entry, "EndTime")
    rows = []
    for detail in entry.get("Details") or []:
        if str(detail.get("PropertyName")).casefold() not in MAINTENANCE_NAMES:
            continue
        rows.append(
            {
                "row": "change",
                "user": str(entry.get("User") or ""),
                "property": str(detail["PropertyName"]),
                "target_type": str(detail.get("TargetType") or ""),
                "target": str(detail.get("TargetName") or ""),
                "new_value": str(detail.get("NewValue") or ""),
                "previous_value": str(detail.get("PreviousValue") or ""),
                "started": times.get("started") or "",
                "ended": times.get("ended") or "",
            }
        )
    return rows


# Catalogs --------------------------------------------------------------------
def _catalogs(ctx: Context) -> list[Row]:
    return ctx.cached("cloud:catalog_rows", lambda: _read_catalogs(ctx))


def _read_catalogs(ctx: Context) -> list[Row]:
    fields = ("Name", "AssignedCount", "UnassignedCount", "UsedCount", "AvailableUnassignedCount")
    fields += ("MinimumFunctionalLevel", "AllocationType", "ProvisioningType")
    listed = _list(ctx, "MachineCatalogs", "machine catalogs")
    made = [row for row in listed if row.get("ProvisioningType") == "MCS"]
    details = {str(row.get("Id")): detail for row, detail in _details(ctx, "MachineCatalogs", made)}
    rows = []
    for source in listed:
        row: Row = {"row": "catalog"} | {name: source[name] for name in fields if name in source}
        detail = details.get(str(source.get("Id")))
        if isinstance(detail, RemoteError):
            row["scheme_error"] = str(detail)
        elif detail is not None:
            scheme = _part(detail, "ProvisioningScheme") or _part(source, "ProvisioningScheme")
            if scheme:
                row["scheme"] = _scheme(scheme)
            else:
                row["scheme_error"] = "Citrix returned no provisioning scheme for this catalog"
        _count(ctx, row, "versions", "MachineCatalog", source, "AgentVersion")
        rows.append(row)
    return rows


def _scheme(source: Row) -> Row:
    row: Row = {}
    for name, key in {
        "ProvisioningSchemeName": "Name",
        "CpuCount": "CpuCount",
        "MemoryMB": "MemoryMB",
        "DiskSize": "DiskSizeGB",
        "CleanOnBoot": "CleanOnBoot",
        "UseFullDiskCloneProvisioning": "UseFullDiskCloneProvisioning",
        "UseWriteBackCache": "UseWriteBackCache",
        "WriteBackCacheMemorySize": "WriteBackCacheMemorySizeMB",
        "WriteBackCacheDiskSize": "WriteBackCacheDiskSizeGB",
    }.items():
        _put(row, name, source, key)
    row["HostingUnitName"] = _part(source, "ResourcePool").get("Name")
    row["IdentityPoolName"] = _part(source, "IdentityPool").get("Name")
    image = _part(source, "CurrentDiskImage", "Image") or _part(source, "MasterImage")
    row["MasterImageVM"] = image.get("XDPath") or image.get("Name")
    _put_time(row, "MasterImageVMDate", _part(source, "CurrentDiskImage"), "Date")
    return row


# Machine counts --------------------------------------------------------------
def _count(ctx: Context, row: Row, name: str, owner: str, source: Row, field: str) -> None:
    """Counts the machines of a catalog or delivery group by one property, as {value: count}."""
    try:
        machines = _of(ctx, owner, source)
    except RemoteError as err:
        row[f"{name}_error"] = str(err)
        return
    if any(field not in machine for machine in machines):
        row[f"{name}_error"] = f"Citrix Cloud did not send {field} for every machine"
        return
    values = ("" if machine[field] is None else str(machine[field]) for machine in machines)
    row[name] = dict(Counter(values))


def _of(ctx: Context, owner: str, source: Row) -> list[Row]:
    def group() -> dict[str, list[Row]]:
        groups: dict[str, list[Row]] = {}
        for machine in _machines(ctx):
            groups.setdefault(str(_part(machine, owner).get("Id")), []).append(machine)
        return groups

    return ctx.cached(f"cloud:machines by {owner}", group).get(str(source.get("Id")), [])


def _count_unused(ctx: Context, row: Row, source: Row) -> None:
    """Machines last used too long ago. One that was never used has no date and is not counted."""
    before = (datetime.now(UTC) - timedelta(days=farm.UNUSED_DAYS)).isoformat()
    try:
        machines = _of(ctx, "DeliveryGroup", source)
    except RemoteError as err:
        row["unused_error"] = str(err)
        return
    last = []
    for machine in machines:
        used: Row = {}
        _put_time(used, "at", machine, "LastConnectionTime")
        if "at" not in used:
            row["unused_error"] = (
                "Citrix Cloud did not send a readable last connection time for every machine"
            )
            return
        last.append(used["at"])
    row["unused"] = {"unused": sum(1 for at in last if at and at < before)}


# Delivery groups and tags ----------------------------------------------------
def _groups(ctx: Context) -> list[Row]:
    listed = _list(ctx, "DeliveryGroups", "delivery groups")
    rows = []
    for source, detail in _details(ctx, "DeliveryGroups", listed):
        full = source if isinstance(detail, RemoteError) else source | detail
        row: Row = {"row": "group", "message": _message(full)}
        fields = ("Name", "TotalDesktops", "DesktopsAvailable", "DesktopsInUse", "DesktopsUnregistered")
        fields += ("SessionSupport", "ShutdownDesktopsAfterUse", "MinimumFunctionalLevel", "Enabled")
        for name in (*fields, "PublishedName", "InMaintenanceMode"):
            _put(row, name, full, name)
        _put(row, "DesktopKind", full, "SharingKind")
        if isinstance(detail, RemoteError):
            _remember(ctx, row, str(detail))
        _count(ctx, row, "versions", "DeliveryGroup", source, "AgentVersion")
        _count(ctx, row, "power", "DeliveryGroup", source, "PowerState")
        _count(ctx, row, "maintenance", "DeliveryGroup", source, "InMaintenanceMode")
        _count_unused(ctx, row, source)
        rows.append(row)
    return rows


def _tags(ctx: Context) -> list[Row]:
    fields = ("Name", "Description")
    tags = _list(ctx, "Tags", "tags")
    return [{"row": "tag"} | {name: tag[name] for name in fields if name in tag} for tag in tags]


# Host connections ------------------------------------------------------------
def _hypervisors(ctx: Context) -> list[Row]:
    listed = _list(ctx, "hypervisors", "host connections", "")
    paused = [row for row in listed if row.get("InMaintenanceMode")]
    details = {str(row.get("Id")): detail for row, detail in _details(ctx, "hypervisors", paused)}
    rows = []
    for source in listed:
        detail = details.get(str(source.get("Id")))
        row: Row = {"row": "hypervisor", "message": _message(detail if isinstance(detail, dict) else source)}
        _put(row, "Name", source, "Name")
        fault = _part(source, "Fault")
        state = fault.get("State")
        fault_state = None if state in (None, "", "None") else str(state)
        if source.get("InMaintenanceMode") is not None:
            row["State"] = "InMaintenanceMode" if source["InMaintenanceMode"] else fault_state or "On"
        if "Fault" in source:
            row["FaultState"] = fault_state
            row["FaultReason"] = fault.get("Reason") if fault_state else None
            row["TimeFaultStateEntered"] = row["FaultStateDuration"] = None
            if fault_state:
                del row["TimeFaultStateEntered"]
                _put_time(row, "TimeFaultStateEntered", fault, "TimeEntered")
                row["FaultStateDuration"] = fault.get("DurationInSeconds")
        try:
            row["MachineCount"] = _hosted(ctx).get(str(source.get("Id")), 0)
        except RemoteError as err:
            _remember(ctx, row, str(err))
        rows.append(row)
    return rows


def _hosted(ctx: Context) -> Counter[str]:
    """How many machines each host connection has."""

    def count() -> Counter[str]:
        machines = _machines(ctx)
        if any("Hosting" not in machine for machine in machines):
            raise RemoteError("protocol", "Citrix Cloud did not send the host connection of every machine")
        return Counter(str(_part(m, "Hosting", "HypervisorConnection").get("Id")) for m in machines)

    return ctx.cached("cloud:hosted", count)


# Connection failures ---------------------------------------------------------
def _failures(ctx: Context) -> list[Row]:
    until = datetime.now(UTC)
    since = until - timedelta(hours=farm.FAILURE_HOURS)
    ctx.progress(f"Reading connection failures from {SOURCE}")
    query = (
        "/monitorodata/ConnectionFailureLogs"
        f"?$filter=FailureDate ge {since:%Y-%m-%dT%H:%M:%SZ} and FailureDate lt {until:%Y-%m-%dT%H:%M:%SZ}"
        "&$select=Id,FailureDate,ConnectionFailureEnumValue"
        "&$expand=Machine($select=Name,DnsName)"
    )
    try:
        found = list(client(ctx).get(f"{query},User($select=Domain,UserName,Upn)"))
    except RemoteError as err:
        if "HTTP 400" not in str(err):
            raise
        found = list(client(ctx).get(query))  # this Monitor version does not join the user
    rows = []
    for source in found:
        code = source.get("ConnectionFailureEnumValue")
        row: Row = {"row": "failure"}
        if code is not None:
            row["ConnectionFailureReason"] = monitor_sources.FAILURE_REASONS.get(code, f"Code {code}")
        _put_time(row, "BrokeringTime", source, "FailureDate")
        machine, user = _part(source, "Machine"), _part(source, "User")
        row["MachineDNSName"], row["MachineName"] = machine.get("DnsName"), machine.get("Name")
        if "User" in source:
            name, domain = user.get("UserName"), user.get("Domain")
            row["BrokeringUserName"] = f"{domain}\\{name}" if name and domain else name
            row["BrokeringUserUPN"] = user.get("Upn")
        rows.append(row)
    return rows


# The view --------------------------------------------------------------------
LOADERS: dict[str, Callable[[Context], list[Row]]] = {
    "infra:audit": _changes,
    "infra:catalogs": _catalogs,
    "infra:groups": _groups,
    "infra:tags": _tags,
    "infra:failures": _failures,
    "infra:hypervisors": _hypervisors,
}


def _remember(ctx: Context, row: Row, reason: str) -> None:
    """Keeps why some fields of a row are missing, for the text of their failed checks."""
    ctx.cached("cloud:lost", dict)[str(row.get("Name"))] = reason


class CloudView(Context):
    """The same run, but parts of the site that infra_farm reads from a controller come from Citrix Cloud."""

    def __init__(self, ctx: Context) -> None:
        self.__dict__.update(ctx.__dict__)  # shares the results, the cache and the stop signal
        self._run = ctx
        self.site = dataclasses.replace(ctx.site, kind="onprem")

    def cached(self, key: str, fn: Callable[[], Any]) -> Any:
        if key == "infra:site":
            return super().cached(key, lambda: (SOURCE, [{"key": "site", "value": _named_site(self._run)}]))
        load = LOADERS.get(key)
        return super().cached(key, (lambda: load(self._run)) if load else fn)

    def failed(self, check: Any, entity: str, reason: str | Exception) -> None:
        if isinstance(check, str) and str(reason).startswith(NOT_SENT):
            if check in NOT_REPORTED:
                self.na(check, entity, NOT_REPORTED[check])
                return
            lost = super().cached("cloud:lost", dict).get(entity)
            reason = lost or str(reason).replace(NOT_SENT, "Citrix Cloud did not send")
        super().failed(check, entity, reason)


def _named_site(ctx: Context) -> Row:
    return {"Name": site_name(ctx)}


def _through_view(collect: Callable[[Context], None]) -> Callable[[Context], None]:
    def run(ctx: Context) -> None:
        collect(CloudView(ctx))

    return run


collect_catalogs = _through_view(infra_objects.collect_catalogs)
collect_groups = _through_view(infra_objects.collect_groups)
collect_failures = _through_view(infra_objects.collect_failures)
collect_hypervisors = _through_view(infra_objects.collect_hypervisors)


def collect_connectors(ctx: Context) -> None:
    infra_servers.collect_connectors(ctx, site_name=site_name)


def collect_storefront(ctx: Context) -> None:
    infra_servers.collect_storefront(ctx, site_name=site_name)


# Machines and sessions -------------------------------------------------------
def inventory(ctx: Context) -> machines_inventory.Inventory:
    """The machine and session list in the form that app/packs/machines_inventory.py describes."""
    return ctx.cached("cloud:inventory", lambda: machines_inventory.parse(_inventory_rows(ctx)))


def _inventory_rows(ctx: Context) -> list[Row]:
    rows: list[Row] = []

    def part(name: str, read: Callable[[], list[Row]]) -> None:
        try:
            rows.extend(read())
        except RemoteError as err:
            rows.append({"row": "error", "part": name, "error": str(err)})

    part("site", lambda: [{"row": "site", "name": site_name(ctx)}])
    part("machines", lambda: [_machine_row(machine) for machine in _machines(ctx)])
    part("sessions", lambda: [_session_row(session) for session in _list(ctx, "Sessions", "sessions")])
    part("catalogs", lambda: [_cache_row(catalog) for catalog in _catalogs(ctx)])
    if any(row["row"] == "machine" and row.get("maintenance") for row in rows):
        part("maintenance", lambda: _maintenance_rows(ctx))
    return [*rows, {"row": "done"}]


def _names(row: Row, machine: Row) -> None:
    _put(row, "dns_name", machine, "DnsName")
    _put(row, "machine_name", machine, "Name")
    for name, key in {"catalog": "MachineCatalog", "delivery_group": "DeliveryGroup"}.items():
        if key in machine:
            row[name] = _part(machine, key).get("Name")


def _machine_row(source: Row) -> Row:
    row: Row = {"row": "machine", "uid": source.get("Uid") or source.get("Id")}
    _names(row, source)
    for name, key in {
        "power_state": "PowerState",
        "registration_state": "RegistrationState",
        "maintenance": "InMaintenanceMode",
        "agent_version": "AgentVersion",
        "tags": "Tags",
        "provisioning_type": "ProvisioningType",
        "load_index": "LoadIndex",
        "session_count": "SessionCount",
        "session_support": "SessionSupport",
        "session_user": "SessionUserName",
    }.items():
        _put(row, name, source, key)
    row["maintenance_message"] = _message(source) or None
    _put(row, "users", source, "AssociatedUsers", lambda users: [n for n in map(_user, users) if n])
    _put_time(row, "last_connection", source, "LastConnectionTime")
    if "Hosting" in source:
        hosting = _part(source, "Hosting")
        row["hosted_on"] = hosting.get("HostingServerName")
        row["image_out_of_date"] = hosting.get("ImageOutOfDate")
    return row


def _session_row(source: Row) -> Row:
    # The API has no Windows session number, so session_id is left out.
    row: Row = {"row": "session", "uid": source.get("Uid") or source.get("Id")}
    _names(row, _part(source, "Machine"))
    _put(row, "user", source, "User", _user)
    for name, key in {
        "state": "State",
        "app_state": "AppState",
        "establishment_duration": "EstablishmentDurationMilliseconds",
        "logon_in_progress": "LogonInProgress",
        "logoff_in_progress": "LogoffInProgress",
    }.items():
        _put(row, name, source, key)
    _put_time(row, "state_changed", source, "StateChangeTime")
    if "Brokering" in source:
        brokering = _part(source, "Brokering")
        row["brokering_user"] = brokering.get("UserName")
        row["brokering_duration"] = brokering.get("DurationMilliseconds")
        row["brokered"] = None
        if brokering:
            del row["brokered"]
            _put_time(row, "brokered", brokering, "Time")
    if "Client" in source:
        row["client_address"] = _part(source, "Client").get("IPAddress")
    if "Connection" in source:
        connection = _part(source, "Connection")
        row["connection_mode"] = connection.get("ConnectionMode")
        protocol = connection.get("Protocol")
        row["protocol"] = protocol.upper() if protocol in ("Hdx", "Rdp") else protocol
    return row


def _cache_row(catalog: Row) -> Row:
    """Whether the machines of a catalog have a write cache. Only MCS catalogs can have one here."""
    row: Row = {"row": "catalog", "name": str(catalog.get("Name")), "write_back_cache": False}
    if catalog.get("ProvisioningType") != "MCS":
        return row
    row["write_back_cache"] = _part(catalog, "scheme").get("UseWriteBackCache")
    if row["write_back_cache"] is None:
        row["error"] = catalog.get("scheme_error") or "Citrix did not say if the catalog has a write cache"
    return row


def _maintenance_rows(ctx: Context) -> list[Row]:
    """Who turned maintenance mode on, for each machine that has it on. The newest change comes last."""
    full_names: dict[str, str] = {}
    for machine in _machines(ctx):
        name = str(machine.get("Name") or "")
        for known in (name, str(machine.get("DnsName") or "")):
            if known:
                full_names[known.casefold()] = name
    rows = []
    for change in _changes(ctx, _log_days(ctx)):
        machine_name = full_names.get(change["target"].casefold())
        turned_on = change["new_value"].casefold().lstrip("$") in ("true", "1")
        if machine_name and turned_on and change["user"]:
            rows.append({"row": "maintenance", "machine": machine_name, "user": change["user"]})
    return rows
