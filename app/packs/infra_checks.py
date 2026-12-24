"""Every infrastructure check: its ID, title, value shape and limits. The rules are in infra_rules.py."""

from __future__ import annotations

from typing import Any

from app.judge import all_running, equals, high, info, low
from app.models import Check, Judge
from app.packs import infra_rules as rules

ONPREM = frozenset({"onprem"})
CLOUD = frozenset({"cloud"})
BOTH = ONPREM | CLOUD

SITE = "Entity: site name"
DATE = 'str, ISO 8601 date and time in UTC, or "" when there is none'
SITE_NAME = "str, the Citrix site name"
CHECKS: list[Check] = []

EXPIRY = {"license_expiry_warning_days": 90, "license_expiry_error_days": 30}
SUPPORT = {"license_support_warning_days": 10, "license_support_error_days": 3}
ACTIVATION = {"license_activation_warning_days": 10, "license_activation_error_days": 3}
DOUBLE = {"license_las_counts_double": False}
MAINTENANCE = {"maintenance_error_percent": 50}


def _add(
    kinds: frozenset[str],
    entity: str,
    id: str,
    title: str,
    judge: Judge,
    doc: str,
    unit: str = "",
    thresholds: dict[str, Any] | None = None,
) -> None:
    CHECKS.append(Check(id, title, kinds, judge, unit, f"{doc}. {entity}", thresholds or {}))


def _site(kinds: frozenset[str], id: str, title: str, judge: Judge, doc: str, **more: Any) -> None:
    _add(kinds, SITE, id, title, judge, doc, **more)


_add(
    ONPREM,
    "Entity: controller name as entered",
    "SITE-01",
    "Controller connection",
    rules.required_ports,
    'dict {"80": bool, "443": bool}, whether a TCP connection opened on each port',
    thresholds={"controller_port_80_required": True, "controller_port_443_required": True},
)
_site(
    CLOUD,
    "SITE-02",
    "Citrix Cloud sign-in",
    info(),
    'str, "Signed in". A refused sign-in is a failed reading',
)
_site(
    ONPREM,
    "SITE-03",
    "Site database",
    rules.text_or(),
    "str, the site database connection string without any password",
)
_site(BOTH, "SITE-04", "Site name", info(), f'{SITE_NAME}. On Citrix Cloud "-" and the site ID may be added')
_site(CLOUD, "SITE-05", "Product version", info(), 'dict {"internal": str, "external": str}')
_site(
    BOTH, "SITE-06", "Citrix PowerShell snap-ins", rules.text_or("None"), "list of str, loaded snap-in names"
)
_site(BOTH, "SITE-07", "Licence server", rules.text_or(), 'str, licence server name, "" when not set')
_site(BOTH, "SITE-08", "Licence server port", rules.text_or(), 'int, or "" when not set')
_site(BOTH, "SITE-09", "Licence edition", rules.edition, 'str, edition code such as "PLT", "" when not set')
_site(BOTH, "SITE-10", "Licence model", rules.text_or(), 'str such as "Concurrent", "" when not set')
_site(BOTH, "SITE-11", "Licence grace period", info(), "bool. A blank value from Citrix is False")
_site(BOTH, "SITE-12", "Licence grace hours left", info(), 'number of hours, or "n/a" when Citrix gives none')
_site(BOTH, "SITE-13", "Connection leasing", rules.text_or(), 'bool, or "" when not set')
_site(BOTH, "SITE-14", "Local host cache", rules.text_or(), 'bool, or "" when not set')
_add(
    BOTH,
    "Entity: target|property|start time",
    "SITE-15",
    "Maintenance mode changes",
    rules.change,
    "dict {user, property, target_type, target, new_value, previous_value: str; started, ended: ISO 8601 UTC}, "
    "one result per change in the last 30 days. Not applicable against the site name when there are none",
)

# Servers: key, title, judge, value, unit, limits. The order is that of the check list. ----------------
CS = "Entity: server name. Not applicable when CrowdStrike is not installed"
FACTS: dict[str, tuple[str, Judge, str, str, dict[str, Any]]] = {
    "ipv4": ("IPv4 address", info(), "list of str", "", {}),
    "ping": ("Ping", rules.ping, 'str, "Success". No reply is a failed reading', "", {}),
    "xdping": (
        "Registration service answer",
        rules.xdping,
        "str, the first line of the answer to an empty POST to /Citrix/CdsController/IRegistrar on port 80, "
        'or "No answer", "Connection refused" or "Connection closed"',
        "",
        {},
    ),
    "services": (
        "Citrix services",
        all_running,
        "dict {service name: state} of the Citrix services that start automatically",
        "",
        {},
    ),
    "crowdstrike": (
        "CrowdStrike sensor",
        rules.crowdstrike,
        'dict {"service": state, "driver": state, "agent_id": bool, whether it has an agent ID}',
        "",
        {},
    ),
    "crowdstrike_tags": ("CrowdStrike group tags", rules.text_or("None"), 'str, "" for none', "", {}),
    "crowdstrike_version": ("CrowdStrike version", rules.text_or(), "str", "", {}),
    "crowdstrike_cid": (
        "CrowdStrike customer ID",
        rules.text_or("Missing"),
        'str, hex, "" when missing',
        "",
        {},
    ),
    "crowdstrike_aid": (
        "CrowdStrike agent ID",
        rules.text_or("Missing"),
        'str, hex, "" when missing',
        "",
        {},
    ),
    "cpu": (
        "Average CPU",
        high("server_cpu_warning_percent", 75, "server_cpu_error_percent", 85, "%"),
        "number, percent, average of 5 samples 1 second apart",
        "%",
        {"server_cpu_warning_percent": 75, "server_cpu_error_percent": 85},
    ),
    "logical_processors": (
        "Logical processors",
        rules.logical_processors,
        "int",
        "",
        {"server_logical_processors_minimum": 2},
    ),
    "sockets": ("Processor sockets", info(), "int", "", {}),
    "cores_per_socket": ("Cores per socket", info(), "int, physical cores", "", {}),
    "memory_percent": (
        "Memory used",
        high("server_memory_used_warning_percent", 75, "server_memory_used_error_percent", 85, "%"),
        "number, percent of physical memory in use",
        "%",
        {"server_memory_used_warning_percent": 75, "server_memory_used_error_percent": 85},
    ),
    "memory_gb": (
        "Installed memory",
        rules.installed_memory,
        "number, GB",
        "GB",
        {"server_memory_warning_gb": 4, "server_memory_error_gb": 2},
    ),
    "disks": (
        "Free disk space",
        low("server_disk_free_warning_percent", 15, "server_disk_free_error_percent", 5, "%"),
        "number, percent free",
        "%",
        {"server_disk_free_warning_percent": 15, "server_disk_free_error_percent": 5},
    ),
    "os_caption": ("Windows edition", info(), "str", "", {}),
    "os_build": ("Windows version", info(), 'str such as "10.0.20348"', "", {}),
    "uptime": (
        "Days since restart",
        rules.uptime,
        "number, days",
        "days",
        {"server_uptime_minimum_days": 1},
    ),
}
HARDWARE = (
    "cpu",
    "logical_processors",
    "sockets",
    "cores_per_socket",
    "memory_percent",
    "memory_gb",
    "disks",
)
SYSTEM = ("os_caption", "os_build", "uptime")
SENSOR = ("crowdstrike", "crowdstrike_tags", "crowdstrike_version", "crowdstrike_cid", "crowdstrike_aid")


def _servers(prefix: str, kinds: frozenset[str], numbered: dict[int, str]) -> dict[str, str]:
    """Add the shared server checks of one family. Returns {fact: check ID}."""
    mapping = {}
    for number, fact in numbered.items():
        title, judge, doc, unit, limits = FACTS[fact]
        entity = CS if fact in SENSOR else "Entity: server name"
        if fact == "disks":
            entity = (
                "Entity: server name|drive, such as srv1|D:, or the server name when no drive could be read"
            )
        mapping[fact] = f"{prefix}-{number:02}"
        _add(kinds, entity, mapping[fact], title, judge, doc, unit, limits)
    return mapping


def _numbered(first: int, facts: tuple[str, ...]) -> dict[int, str]:
    return dict(enumerate(facts, first))


CONTROLLER_FACTS = _servers(
    "DDC", ONPREM, {**_numbered(2, ("ipv4", "ping", "xdping")), **_numbered(8, SENSOR + HARDWARE + SYSTEM)}
)
CONNECTOR_FACTS = _servers(
    "CC", CLOUD, _numbered(1, ("ipv4", "ping", "xdping", "services", *SENSOR, *HARDWARE, *SYSTEM))
)
STOREFRONT_FACTS = _servers(
    "SF", BOTH, _numbered(1, ("ipv4", "ping", "services", *SENSOR, *HARDWARE, *SYSTEM))
)
for _id, _title, _judge, _doc in (
    ("DDC-01", "Controller version", info(), "str"),
    ("DDC-05", "Controller state", equals("Active"), 'str such as "Active"'),
    ("DDC-06", "Registered desktops", info(), "int"),
    ("DDC-07", "Active site services", rules.text_or("None"), "list of str"),
    ("DDC-23", "Site name", info(), SITE_NAME),
):
    _add(ONPREM, "Entity: controller name", _id, _title, _judge, _doc)
_add(CLOUD, "Entity: server name", "CC-20", "Site name", info(), SITE_NAME)
_add(BOTH, "Entity: server name", "SF-19", "Site name", info(), SITE_NAME)

# Licensing ----------------------------------------------------------------------------------------------
SERVER = "Entity: licence server name"
POOL = "Entity: server|product code, with |overdraft added for its overdraft licences"
LICENCE = "Entity: server|product|edition|type"
QUANTITY = (
    'dict {"quantity": int as reported, "source": "las" or "inventory"}, "las" for the activation service'
)
for _args in (
    (SERVER, "LIC-01", "Licence server connection", info(), "list of str, the ways the server answered"),
    (
        SITE,
        "LIC-02",
        "Support date this version needs",
        rules.minimum_support_date,
        f"{DATE}. The earliest support end date the installed version accepts, not an expiry date",
    ),
    (POOL, "LIC-03", "Classic licence server", info(), "str"),
    (POOL, "LIC-04", "Classic licences", info(), "int, licences in the pool without overdraft"),
    (POOL, "LIC-05", "Classic licences in use", rules.pool_in_use, 'dict {"in_use": int, "quantity": int}'),
    (
        POOL,
        "LIC-06",
        "Classic licences available",
        rules.available,
        'dict {"available": int, "quantity": int}',
    ),
    (LICENCE, "LIC-07", "Licence server", info(), "str"),
    (LICENCE, "LIC-08", "Licence product", info(), "str"),
    (LICENCE, "LIC-09", "Licence edition", rules.text_or("n/a"), 'str, "" when not given'),
    (LICENCE, "LIC-10", "Licence type", rules.text_or("n/a"), 'str, "" when not given'),
    (LICENCE, "LIC-11", "Licence quantity", rules.quantity, QUANTITY, "", DOUBLE),
    (
        LICENCE,
        "LIC-12",
        "Licences in use",
        rules.in_use,
        QUANTITY.replace("{", '{"in_use": int, '),
        "",
        {**DOUBLE, "license_in_use_warning_percent": 90},
    ),
    (
        LICENCE,
        "LIC-13",
        "Licences available",
        rules.available,
        'dict {"available": int, "quantity": int as reported}',
    ),
    (
        LICENCE,
        "LIC-14",
        "Licence expiry",
        rules.expires(*EXPIRY, "info", "No expiry date"),
        DATE,
        "",
        EXPIRY,
    ),
    (LICENCE, "LIC-15", "Licence support end", rules.support_date, DATE),
    (
        SERVER,
        "LIC-16",
        "Activation service licence",
        info(),
        "dict {product, edition, type, quantity: str}",
    ),
    (SERVER, "LIC-17", "Licensed sessions", info(), "int, active licensed sessions"),
    (
        SERVER,
        "LIC-18",
        "Customer support end",
        rules.expires(*SUPPORT, "unknown", "The licence server gives no support end date"),
        f"{DATE}. From the first licence of the activation service",
        "",
        SUPPORT,
    ),
    (SERVER, "LIC-19", "Grace period in use", rules.grace_period, "bool. A blank value from Citrix is False"),
    (SERVER, "LIC-20", "Grace hours left", rules.grace_hours, 'number of hours, or "n/a"'),
    (
        SERVER,
        "LIC-21",
        "Activation service connection",
        rules.las_connected,
        'dict {"uses_las": bool, "status": str from the controller, "" for none, "server_answers": bool or null '
        "when it was not tried}",
    ),
    (SERVER, "LIC-22", "Activation status", rules.activation, 'str such as "Activated", "" when not given'),
    (
        SERVER,
        "LIC-23",
        "Activation expiry",
        rules.expires(*ACTIVATION, "info", "No expiry date"),
        DATE,
        "",
        ACTIVATION,
    ),
    (
        SERVER,
        "LIC-24",
        "Licence expiry alert",
        rules.expiry_alert,
        f"dict {{licence: {DATE}}}, every licence on the server",
        "",
        EXPIRY,
    ),
    (SERVER, "LIC-25", "Licence expiry in the report", rules.expiry_alert, "dict, as LIC-24", "", EXPIRY),
    (
        LICENCE,
        "LIC-26",
        "Double licence count",
        rules.double_count,
        "int, quantity as reported by the activation service",
        "",
        DOUBLE,
    ),
):
    _add(ONPREM, *_args)

# Catalogs, groups and tags --------------------------------------------------------------------------------
CATALOG = "Entity: catalog name"
MCS = f"{CATALOG}. Not applicable to catalogs without Machine Creation Services"
GROUP = "Entity: delivery group name"
LEVEL = (
    'dict {"current": functional level such as "L7_20", "versions": {agent version: number of machines}}, '
    '"" as the version for machines that never reported one'
)
for _args in (
    (CATALOG, "CAT-01", "Assigned to users", info(), "int"),
    (CATALOG, "CAT-02", "Not assigned to users", info(), "int"),
    (CATALOG, "CAT-03", "In a delivery group", info(), "int"),
    (CATALOG, "CAT-04", "Not in a delivery group", rules.waiting_machines, "int"),
    (CATALOG, "CAT-05", "Functional level", info(), 'str such as "L7_20"'),
    (CATALOG, "CAT-06", "Allocation type", info(), 'str such as "Random"'),
    (CATALOG, "CAT-07", "Provisioning type", info(), 'str such as "MCS"'),
    (
        MCS,
        "CAT-08",
        "Machine creation details",
        info(),
        "dict {property name: value}, only those Citrix gives",
    ),
    (MCS, "CAT-09", "Master image snapshot", rules.image_path, "str, the full XDHyp path as Citrix gives it"),
    (
        MCS,
        "CAT-10",
        "Master image date",
        rules.image_age,
        "str, ISO 8601 date and time in UTC",
        "",
        {"master_image_maximum_age_days": 90},
    ),
    (MCS, "CAT-11", "Full disk clone", info(), "bool"),
    (MCS, "CAT-12", "Write-back cache", info(), "bool"),
    (MCS, "CAT-13", "Write-back cache memory", rules.text_or(), 'int, MB, or "" when not set', "MB"),
    (CATALOG, "CAT-14", "Recommended functional level", rules.functional_level("catalog"), LEVEL),
    (CATALOG, "CAT-15", "Site name", info(), SITE_NAME),
    (GROUP, "DG-01", "Published name", rules.text_or(), 'str, "" when not set'),
    (GROUP, "DG-02", "Machines", info(), "int"),
    (GROUP, "DG-03", "Machines available", info(), "int"),
    (GROUP, "DG-04", "Desktop kind", info(), 'str, "Private" or "Shared"'),
    (GROUP, "DG-05", "Session support", info(), 'str, "SingleSession" or "MultiSession"'),
    (
        GROUP,
        "DG-06",
        "Shut down after use",
        rules.shutdown_after_use,
        'dict {"shutdown": bool, "session_support": str}',
    ),
    (GROUP, "DG-07", "Functional level", info(), 'str such as "L7_20"'),
    (GROUP, "DG-08", "Machines in use", info(), "int. Not applicable to multi-session groups"),
    (
        GROUP,
        "DG-09",
        "Machines free",
        rules.desktops_free,
        "int, DesktopsAvailable as Citrix gives it. Only for shared single-session groups",
    ),
    (GROUP, "DG-10", "Enabled", equals(True, otherwise="warning"), "bool"),
    (
        GROUP,
        "DG-11",
        "Maintenance mode",
        rules.maintenance,
        'dict {"on": bool, "user": str or null, "message": str}',
    ),
    (
        GROUP,
        "DG-12",
        "Unregistered machines",
        rules.unregistered,
        'dict {"count": int, "in_maintenance": bool, whether the group is}',
    ),
    (GROUP, "DG-13", "Power state unknown", rules.none_wanted("error"), "int, machines"),
    (
        GROUP,
        "DG-14",
        "Not used in 90 days",
        rules.none_wanted("warning"),
        "int, machines whose last connection was over 90 days ago",
    ),
    (
        GROUP,
        "DG-15",
        "Share in maintenance",
        rules.maintenance_percent,
        'dict {"in_maintenance": int, "total": int}, machines',
        "",
        MAINTENANCE,
    ),
    (
        GROUP,
        "DG-16",
        "Machines in maintenance",
        rules.maintenance_count,
        'dict {"in_maintenance": int, "total": int}, machines',
        "",
        MAINTENANCE,
    ),
    (GROUP, "DG-17", "Recommended functional level", rules.functional_level("group"), LEVEL),
    (GROUP, "DG-18", "Site name", info(), SITE_NAME),
    ("Entity: tag name", "TAG-01", "Tag", info(), "str"),
    ("Entity: tag name", "TAG-02", "Tag description", rules.text_or("None"), 'str, "" for none'),
    ("Entity: tag name", "TAG-03", "Site name", info(), SITE_NAME),
):
    _add(BOTH, *_args)

# Failures and host connections ------------------------------------------------------------------------------
FAILURE = "Entity: machine|time|user, one per failure in the last 12 hours"
CONNECTION = "Entity: host connection name"
for _args in (
    (FAILURE, "FAIL-01", "Machine", rules.text_or("No machine"), 'str, "" when none was chosen'),
    (FAILURE, "FAIL-02", "Time", rules.date_or("Not known"), DATE),
    (
        FAILURE,
        "FAIL-03",
        "Failure reason",
        rules.failure_reason,
        'str such as "RegistrationTimeout". "None" against the site name when there were no failures',
    ),
    (FAILURE, "FAIL-04", "User", rules.text_or("Not known"), 'str, "" when not known'),
    (FAILURE, "FAIL-05", "User principal name", rules.text_or("Not known"), 'str, "" when not known'),
    (FAILURE, "FAIL-06", "Site name", info(), SITE_NAME),
    (CONNECTION, "HYP-01", "Host connection", info(), "str"),
    (
        CONNECTION,
        "HYP-02",
        "State",
        rules.hypervisor_state,
        'dict {"state": str such as "On", "user": str or null, "message": str}',
    ),
    (CONNECTION, "HYP-03", "Ready", rules.ready, "bool"),
    (CONNECTION, "HYP-04", "Machines", info(), "int"),
    (CONNECTION, "HYP-05", "Fault", rules.fault_state, 'str, "" or "None" for no fault'),
    (CONNECTION, "HYP-06", "Fault reason", rules.text_or("None"), 'str, "" for none'),
    (CONNECTION, "HYP-07", "Fault since", rules.date_or("No fault"), DATE),
    (CONNECTION, "HYP-08", "Fault duration", rules.duration, 'number of seconds, or "" for no fault'),
    (CONNECTION, "HYP-09", "Site name", info(), SITE_NAME),
):
    _add(BOTH, *_args)

CHECKS.sort(key=lambda check: check.id)


def ids(*prefixes: str) -> tuple[str, ...]:
    return tuple(check.id for check in CHECKS if check.id.split("-")[0] in prefixes)
