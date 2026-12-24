"""Rules for single-session (VDI) and multi-session (RDS) machines.

Both families share one rule for each fact. A fact has a short key; VDI and RDS map keys to check IDs.
Text values from Citrix may be "" when Citrix holds nothing. A value that could not be read is never sent here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import Any

from app.judge import high, info, low, one_of, show
from app.models import Check, Judge, Verdict

BOTH = frozenset({"onprem", "cloud"})
Limits = dict[str, Any]

CACHE_TYPES = {
    0: ("error", "private mode, read and write"),
    1: ("error", "on the PVS server's hard disk"),
    3: ("warning", "in device memory"),
    4: ("warning", "on the device hard disk"),
    7: ("error", "on the PVS server's hard disk, persistent"),
    8: ("error", "on the device hard disk, persistent"),
    9: ("ok", "in device memory with overflow to hard disk"),
    10: ("error", "private mode, asynchronous"),
    11: ("error", "on the PVS server's hard disk, persistent, asynchronous"),
    12: ("ok", "in device memory with overflow to hard disk, asynchronous"),
}
LICENCE_GOOD = (
    "license renewed successfully",
    "license acquired successfully",
    "platform detection successful",
)
LICENCE_BAD = (
    "failed to acquire license",
    "failed to renew license",
    "failed server communication",
    "license has expired",
    "no active license found",
)
LICENSING_TYPES = {2: "Per device", 4: "Per user", 5: "Not configured", 6: "Other"}
LICENSING_NOT_CONFIGURED = (1, 5)
RUNNING = "running"
NOT_INSTALLED = "Not installed"


def same(value: Any, wanted: Any) -> bool:
    return str(value).casefold() == str(wanted).casefold()


def running(state: Any) -> bool:
    return same(state, RUNNING)


# Rules ---------------------------------------------------------------------
def _name(value: str, _t: Limits) -> Verdict:
    if value:
        return Verdict("info", value)
    return Verdict("error", "No DNS name. Check the machine's account in Active Directory and its catalog")


def _addresses(value: list[str], _t: Limits) -> Verdict:
    return Verdict("info", show(value)) if value else Verdict("warning", "The name is not in DNS")


def _blank_is(status: str, text: str) -> Judge:
    def judge(value: str, _t: Limits) -> Verdict:
        return Verdict("info", value) if value else Verdict(status, text)  # type: ignore[arg-type]

    return judge


def _tested(otherwise: str) -> Judge:
    """value: {"ok": bool, "detail": str}"""

    def judge(value: dict[str, Any], _t: Limits) -> Verdict:
        if value["ok"]:
            return Verdict("ok", value["detail"] or "Yes")
        return Verdict(otherwise, value["detail"] or "No")  # type: ignore[arg-type]

    return judge


def _uptime(days: int, t: Limits) -> Verdict:
    text = f"{days} day{'' if days == 1 else 's'}"
    if days > t["vda_uptime_error_days"]:
        return Verdict("error", text)
    return Verdict("warning" if days > t["vda_uptime_warning_days"] else "ok", text)


def _processors(count: int, t: Limits) -> Verdict:
    if count < 1:
        return Verdict("unknown", "No processors were reported")
    return Verdict("warning" if count <= t["vda_processors_warning_at"] else "info", str(count))


def _cores(value: list[int], _t: Limits) -> Verdict:
    if not isinstance(value, list) or not value:
        return Verdict("unknown", "No processor cores were reported")
    return Verdict("info", str(value[0]) if len(set(value)) == 1 else show(value))


def _good_is_info(judge: Judge) -> Judge:
    def wrapped(value: Any, t: Limits) -> Verdict:
        found = judge(value, t)
        return Verdict("info", found.text) if found.status == "ok" else found

    return wrapped


def _yes_is_ok(value: bool, _t: Limits) -> Verdict:
    return Verdict("ok" if value else "info", show(value))


def _cache_type(value: int, _t: Limits) -> Verdict:
    status, text = CACHE_TYPES.get(value, ("unknown", "not a type this app knows"))
    return Verdict(status, f"{value}: {text}")  # type: ignore[arg-type]


def _cache_fault(t: Limits) -> str:
    return "warning" if t["vda_write_cache_error_as_warning"] else "error"


def _cache_drive(value: dict[str, Any], t: Limits) -> Verdict:
    labels = {str(label).casefold() for label in listed(t["vda_write_cache_labels"])}
    drive = f"{value['drive']}:"
    if not value["present"]:
        return Verdict(_cache_fault(t), f"Drive {drive} is missing")  # type: ignore[arg-type]
    if str(value["label"] or "").strip().casefold() not in labels:
        label = value["label"] or "no label"
        return Verdict(_cache_fault(t), f"Drive {drive} ({label}) is not a write cache drive")  # type: ignore[arg-type]
    free = value["free_percent"]
    if free is None:
        return Verdict("unknown", f"The free space on {drive} was not reported")
    text = f"{free:g} % free on {drive}"
    if free < t["vda_write_cache_free_error_below_percent"]:
        return Verdict(_cache_fault(t), text)  # type: ignore[arg-type]
    return Verdict("warning" if free < t["vda_write_cache_free_warning_below_percent"] else "ok", text)


def _cache_file(value: dict[str, Any], t: Limits) -> Verdict:
    largest = float(t[f"vda_{value['kind']}_write_cache_max_gb"])
    percent = value["size_gb"] / largest * 100
    text = f"{value['size_gb']:.2f} GB, {percent:.0f} % of {largest:g} GB"
    if percent >= t["vda_write_cache_file_error_percent"]:
        return Verdict(_cache_fault(t), text)  # type: ignore[arg-type]
    return Verdict("warning" if percent >= t["vda_write_cache_file_warning_percent"] else "ok", text)


def _nvidia_licence(line: str, _t: Limits) -> Verdict:
    if any(phrase in line.casefold() for phrase in LICENCE_GOOD):
        return Verdict("ok", line)
    return Verdict("error", line or "The NVIDIA log holds no licence event")


def _print_service(state: str, t: Limits) -> Verdict:
    if running(state):
        return Verdict("ok", state)
    return Verdict("warning" if t["vda_print_service_warning_only"] else "error", state)


def _fslogix(value: dict[str, Any], _t: Limits) -> Verdict:
    states = value["services"]
    if all(same(s, NOT_INSTALLED) for s in states.values()):
        return Verdict("info", NOT_INSTALLED)
    if value["enabled"] != 1:
        return Verdict("info", "Installed, profiles not turned on")
    stopped = [name for name, state in states.items() if not running(state)]
    return Verdict("error", "On, but not running: " + ", ".join(stopped)) if stopped else Verdict("ok", "On")


def _upm(value: dict[str, Any], _t: Limits) -> Verdict:
    if same(value["service"], NOT_INSTALLED):
        return Verdict("info", NOT_INSTALLED)
    if value["active"] is None:
        return Verdict("info", "Installed, not configured")
    if value["active"] != 1:
        return Verdict("info", f"Turned off by {value['source']}")
    if not running(value["service"]):
        return Verdict("info", f"On in {value['source']}, but the service is {value['service'].casefold()}")
    return Verdict("ok", f"On, set by {value['source']}")


def _wem(value: dict[str, Any], _t: Limits) -> Verdict:
    services = value["services"]
    if all(same(s["state"], NOT_INSTALLED) for s in services.values()):
        return Verdict("info", NOT_INSTALLED)
    if all(same(s["start"], "Disabled") for s in services.values()):
        return Verdict("info", "Installed, turned off")
    stopped = [name for name, s in services.items() if not running(s["state"])]
    if stopped:
        return Verdict("error", "Not running: " + ", ".join(stopped))
    if value["registered"] is None:
        return Verdict("unknown", "Running, but the agent's event log could not be read")
    if not value["registered"]:
        return Verdict("info", "Running, no recent registration in the event log")
    return Verdict("ok", f"Registered {value['configuration_set']}".strip())


def _mtu(value: dict[str, Any], _t: Limits) -> Verdict:
    if value["mtu"] is None:
        return Verdict("info", f"{value['transport']}, EDT is not in use")
    return Verdict("info", str(value["mtu"]))


def _sensor(value: dict[str, Any], _t: Limits) -> Verdict:
    parts = {"service": value["service"], "driver": value["driver"]}
    stopped = [f"{name} {str(state).casefold()}" for name, state in parts.items() if not running(state)]
    if stopped:
        return Verdict("error", "The sensor is not running: " + ", ".join(stopped))
    if value["has_agent_id"] is None:
        return Verdict("unknown", "Running, but the agent ID could not be read")
    return (
        Verdict("ok", "Running")
        if value["has_agent_id"]
        else Verdict("warning", "Running without an agent ID")
    )


def _registration(value: dict[str, Any], _t: Limits) -> Verdict:
    state = value["registration"]
    if same(state, "Registered"):
        return Verdict("ok", state)
    if same(state, "Initializing"):
        return Verdict("warning", state)
    if same(value["power"], "Off"):
        return Verdict("info", f"{state}, the machine is off")
    return Verdict("error", state or "No state")


def _maintenance(value: dict[str, Any], _t: Limits) -> Verdict:
    if not value["on"]:
        return Verdict("ok", "Off")
    who = f"On, set by {value['user']}" if value["user"] else "On"
    return Verdict("warning", ". ".join(p for p in (who, value["message"], value["note"]) if p))


def _agent_version(value: dict[str, Any], t: Limits) -> Verdict:
    version = value["version"]
    if not version:
        return Verdict("info", "Not reported")
    idle = same(value["registration"], "Unregistered") or same(value["power"], "Off")
    if idle or any(fnmatchcase(version, p) for p in listed(t["vda_supported_versions"])):
        return Verdict("info", version)
    return Verdict("warning", f"{version} is not on the list of supported versions")


def _image(value: dict[str, Any], _t: Limits) -> Verdict:
    text = "The machine still uses an older image" if value["out_of_date"] else "Up to date"
    if same(value["power"], "Off"):
        return Verdict("info", text)
    return Verdict("error" if value["out_of_date"] else "ok", text)


def _last_connection(value: dict[str, Any], t: Limits) -> Verdict:
    days = value["days_ago"]
    if days is None:
        return Verdict("info", "No connection on record")
    text = f"{int(days)} day{'' if int(days) == 1 else 's'} ago"
    if days > t["vda_last_connection_error_days"]:
        return Verdict("error", text)
    return Verdict("warning" if days > t["vda_last_connection_warning_days"] else "ok", text)


def _expired_events(count: int, _t: Limits) -> Verdict:
    if count > 0:
        return Verdict(
            "error", f"The licensing grace period has expired ({count} events since the last start)"
        )
    return Verdict("info", "No expiry event since the last start")


def _grace(value: dict[str, Any], t: Limits) -> Verdict:
    days, expired = value["days"], value["expired_events"]
    if expired:
        return Verdict("error", "The grace period has expired. Set up RDS licensing")
    if days > 0:
        text = f"{days} day{'' if days == 1 else 's'} left"
        if days < t["vda_rds_grace_error_below_days"]:
            return Verdict("error", text)
        return Verdict("warning" if days < t["vda_rds_grace_warning_below_days"] else "ok", text)
    if value["licensing_type"] in LICENSING_NOT_CONFIGURED or value["license_servers"] == []:
        return Verdict("error", "No grace period is running and RDS licensing is not set up")
    if None in (expired, value["licensing_type"], value["license_servers"]):
        return Verdict("unknown", "No grace period is running, but the licensing settings could not be read")
    return Verdict("ok", "Licensed, no grace period is running")


def _server_mode(mode: int, _t: Limits) -> Verdict:
    if mode == 1:
        return Verdict("ok", "Application server")
    return Verdict("error", "Remote administration only. The Remote Desktop Session Host role is not active")


def _licensing_name(name: str, _t: Limits) -> Verdict:
    return Verdict("error", "Unknown") if not name or same(name, "Unknown") else Verdict("info", name)


def _licensing_type(number: int, _t: Limits) -> Verdict:
    if number in LICENSING_NOT_CONFIGURED:
        return Verdict("warning", "Not configured")
    return Verdict(
        "info", f"{number}: {LICENSING_TYPES[number]}" if number in LICENSING_TYPES else str(number)
    )


def _license_servers(servers: list[str], _t: Limits) -> Verdict:
    return Verdict("info", show(servers)) if servers else Verdict("error", "No licence server is set")


def _sessions(value: dict[str, int], _t: Limits) -> Verdict:
    text = f"{value['sessions']} sessions, {value['users']} users"
    return Verdict("error" if value["sessions"] > value["users"] else "info", text)


def _gpu(value: dict[str, Any], _t: Limits) -> Verdict:
    names = [g["name"] or "Unnamed GPU" for g in value["gpus"]]
    return Verdict("info", f"{show(names)}; driver {value['driver'] or 'not reported'}")


def listed(value: Any) -> list[str]:
    """A list setting may arrive as a list or as text with commas."""
    parts = value.split(",") if isinstance(value, str) else value
    return [str(p).strip() for p in parts if str(p).strip()]


# Catalogue -----------------------------------------------------------------
TESTED = '{"ok": bool, "detail": str}: whether the connection worked, and what went wrong or ""'
GB = "number, GB (1024^3 bytes)"
CACHE_FAULT = {"vda_write_cache_error_as_warning": True}
CPU = high("vda_cpu_warning_percent", 75, "vda_cpu_error_percent", 85, " %")
MEMORY_USED = high("vda_memory_used_warning_percent", 75, "vda_memory_used_error_percent", 85, " %")
DISK = low("vda_disk_free_warning_below_percent", 15, "vda_disk_free_error_below_percent", 5, " % free")
LOAD = high("vda_load_index_warning", 6000, "vda_load_index_error", 8500)
MEMORY = _good_is_info(low("vda_memory_warning_below_gb", 4, "vda_memory_error_below_gb", 2, " GB"))
DISK_LIMITS = {"vda_disk_free_warning_below_percent": 15, "vda_disk_free_error_below_percent": 5}


@dataclass(frozen=True)
class Fact:
    title: str
    judge: Judge
    value_doc: str
    unit: str = ""
    thresholds: Limits = field(default_factory=dict)


def _text(empty: str = "None") -> Judge:
    return info(lambda v: show(v) if v != "" else empty)


FACTS: dict[str, Fact] = {
    "name": Fact("Machine name", _name, 'str: DNS name, "" when Citrix has none'),
    "ip": Fact("IP address", _addresses, "list[str]: addresses in DNS, [] when the name is not found"),
    "catalog": Fact("Machine catalog", _text(), 'str: catalog name, "" when none'),
    "group": Fact(
        "Delivery group", _blank_is("warning", "Not in a delivery group"), 'str: name, "" when none'
    ),
    "power": Fact(
        "Power state",
        one_of({"On": "ok", "Unmanaged": "ok", "Off": "info"}, otherwise="error"),
        "str: Get-BrokerMachine PowerState, for example On, Off, Unmanaged, Unknown",
    ),
    "ping": Fact("Ping", lambda v, _t: Verdict("ok", f"{v:g} ms"), "number: reply time in ms", "ms"),
    "winrm": Fact("Remote management (WinRM)", _tested("warning"), TESTED),
    "wmi": Fact("WMI", _tested("warning"), TESTED),
    "unc": Fact("Administrative share (C$)", _tested("warning"), TESTED),
    "connection": Fact("Machine can be reached", _tested("error"), TESTED),
    "uptime": Fact(
        "Days since last start",
        _uptime,
        "int: whole days since the last start",
        "days",
        {"vda_uptime_warning_days": 7, "vda_uptime_error_days": 21},
    ),
    "cpu_percent": Fact(
        "Processor use",
        CPU,
        "number 0-100: average of 5 samples, 1 second apart",
        "%",
        {"vda_cpu_warning_percent": 75, "vda_cpu_error_percent": 85},
    ),
    "processors": Fact(
        "Logical processors", _processors, "int: total of all sockets", "", {"vda_processors_warning_at": 1}
    ),
    "sockets": Fact("Processor sockets", info(), "int: number of processor sockets"),
    "cores": Fact("Cores in each socket", _cores, "list[int]: physical cores, one number for each socket"),
    "memory_percent": Fact(
        "Memory use",
        MEMORY_USED,
        "number 0-100: visible memory in use",
        "%",
        {"vda_memory_used_warning_percent": 75, "vda_memory_used_error_percent": 85},
    ),
    "memory_gb": Fact(
        "Memory installed",
        MEMORY,
        GB,
        "GB",
        {"vda_memory_warning_below_gb": 4, "vda_memory_error_below_gb": 2},
    ),
    "disk_c": Fact(
        "Free space on C:", DISK, "number 0-100: free space; entity is machine|C:", "%", DISK_LIMITS
    ),
    "disk_other": Fact(
        "Free space on other drives",
        DISK,
        "number 0-100: free space; entity is machine|letter:, one for each drive in vda_data_drives",
        "%",
        {**DISK_LIMITS, "vda_data_drives": ["D"]},
    ),
    "os_caption": Fact("Windows edition", _text(), "str: Win32_OperatingSystem Caption"),
    "os_build": Fact("Windows build", _text(), "str: Win32_OperatingSystem Version, for example 10.0.20348"),
    "is_pvs": Fact("Provisioned by PVS", _yes_is_ok, "bool: Personality.ini has a WriteCacheType"),
    "cache_type": Fact("Write cache type", _cache_type, "int: WriteCacheType from Personality.ini"),
    "vdisk": Fact("PVS vDisk", _text(), "str: DiskName from Personality.ini"),
    "is_mcs": Fact(
        "Provisioned by MCS", _yes_is_ok, "bool: the personality file has ListOfDDCs, not WriteCacheType"
    ),
    "disk_mode": Fact("Disk mode", _text(), "str: Standard, Private, or the raw DiskMode"),
    "cache_drive": Fact(
        "Write cache drive free space",
        _cache_drive,
        '{"drive": letter, "present": bool, "label": str|null, "free_percent": whole number|null}. '
        "Send only where a write cache is expected",
        "%",
        {
            "vda_write_cache_drive": "D",
            "vda_write_cache_labels": [
                "MCSWCDisk",
                "WCDisk",
                "Cache",
                "WriteCache",
                "Write Cache",
                "CacheDisk",
                "WRcache",
            ],
            "vda_write_cache_free_warning_below_percent": 15,
            "vda_write_cache_free_error_below_percent": 10,
            **CACHE_FAULT,
        },
    ),
    "cache_file": Fact(
        "Write cache file size",
        _cache_file,
        '{"kind": "pvs"|"mcs", "size_gb": number}: size of vdiskdif.vhdx (pvs) or mcsdif.vhdx (mcs)',
        "GB",
        {
            "vda_pvs_write_cache_max_gb": 40,
            "vda_mcs_write_cache_max_gb": 80,
            "vda_write_cache_file_warning_percent": 50,
            "vda_write_cache_file_error_percent": 80,
            **CACHE_FAULT,
        },
    ),
    "nvidia_driver": Fact("NVIDIA driver", _text(), "str: driver version, for example 551.61"),
    "nvidia_licence": Fact(
        "NVIDIA licence",
        _nvidia_licence,
        'str: the latest licence event line in the NVIDIA log, "" when the log has none',
    ),
    "spooler": Fact(
        "Print Spooler service",
        _print_service,
        'str: service state, for example Running, Stopped, or "Not installed"',
        "",
        {"vda_print_service_warning_only": False},
    ),
    "citrix_print": Fact(
        "Citrix Print Manager service",
        _print_service,
        'str: state of cpsvc, for example Running, Stopped, or "Not installed"',
        "",
        {"vda_print_service_warning_only": False},
    ),
    "fslogix": Fact(
        "FSLogix profiles",
        _fslogix,
        '{"services": {"frxsvc": state, "frxccds": state}, "enabled": Profiles\\Enabled int|null, '
        '"office_enabled": ODFC\\Enabled int|null, "locations": list[str]}. State may be "Not installed"',
    ),
    "upm": Fact(
        "Citrix Profile Management",
        _upm,
        '{"service": state of ctxProfile, "active": ServiceActive 1|0|null when not set anywhere, '
        '"source": "policy"|"the .ini file"|""}',
    ),
    "wem": Fact(
        "Workspace Environment Management",
        _wem,
        '{"services": {"WemAgentSvc"|"WemLogonSvc": {"state": str, "start": str}}, '
        '"registered": bool, or null when the log could not be read, "configuration_set": str}',
        "",
        {"vda_wem_registration_minutes": 30},
    ),
    "display": Fact("Display mode", _text(), "str: graphics mode of the user's session"),
    "mtu": Fact("EDT packet size (MTU)", _mtu, '{"transport": "UDP"|"TCP", "mtu": int, or null for TCP}'),
    "cs_enabled": Fact(
        "CrowdStrike sensor",
        _sensor,
        '{"service": state, "driver": state, "has_agent_id": bool, or null when it could not be read}. '
        "Not applicable when not installed",
    ),
    "cs_version": Fact("CrowdStrike version", _text(), "str: DisplayVersion of the sensor"),
    "cs_cid": Fact("CrowdStrike customer ID", _text("Missing"), 'str: hexadecimal, "" when missing'),
    "cs_tags": Fact("CrowdStrike group tags", info(), "list[str]: grouping tags"),
    "cs_aid": Fact("CrowdStrike agent ID", _text("Missing"), 'str: hexadecimal, "" when missing'),
    "registration": Fact(
        "Registration state",
        _registration,
        '{"registration": RegistrationState str, "power": PowerState str}',
    ),
    "maintenance": Fact(
        "Maintenance mode",
        _maintenance,
        '{"on": bool, "user": who turned it on str|null, "message": str|null, "note": why the user is not known, or ""}',
        "",
        {"vda_maintenance_log_days": 30},
    ),
    "hosted_on": Fact("Hosting server", _text("Not known"), 'str: hypervisor host, "" when not known'),
    "vda_version": Fact(
        "VDA version",
        _agent_version,
        '{"version": AgentVersion str or "", "registration": str, "power": str}',
        "",
        {"vda_supported_versions": ["2203.*", "2402.*", "2507.*", "2603.*"]},
    ),
    "users": Fact("Associated users", info(), "list[str]: AssociatedUserNames"),
    "tags": Fact("Tags", info(), "list[str]: tag names"),
    "image": Fact(
        "MCS image is up to date",
        _image,
        '{"out_of_date": bool, "power": PowerState str}. Not applicable unless the machine is made by MCS',
    ),
    "last_connection": Fact(
        "Last connection",
        _last_connection,
        '{"last": UTC ISO time|null, "days_ago": number|null}: null when there was never a connection',
        "days",
        {"vda_last_connection_warning_days": 30, "vda_last_connection_error_days": 90},
    ),
    "site": Fact("Site name", _text(), "str: Citrix site name"),
    "gpu": Fact(
        "NVIDIA GPU details",
        _gpu,
        '{"gpus": [{"name", "type", "features": [], "products": [], "licensed": bool|null}], '
        '"driver": str, "license_server": str}',
    ),
    "rds_expired": Fact(
        "RDS grace period expired",
        _expired_events,
        "int: count of event 1069 (RemoteConnectionManager/Admin) since the last start",
    ),
    "rds_grace": Fact(
        "RDS licensing grace period",
        _grace,
        '{"days": int, "expired_events": int|null, "licensing_type": int|null, "license_servers": list[str]|null}: '
        "null marks a part that could not be read",
        "days",
        {"vda_rds_grace_warning_below_days": 10, "vda_rds_grace_error_below_days": 5},
    ),
    "rds_mode": Fact(
        "Terminal server mode", _server_mode, "int: 1 application server, 0 remote administration"
    ),
    "rds_name": Fact("RDS licensing mode name", _licensing_name, 'str: LicensingName, or ""'),
    "rds_type": Fact(
        "RDS licensing type", _licensing_type, "int: LicensingType, 2 per device, 4 per user, 5 not set"
    ),
    "rds_servers": Fact("RDS licence servers", _license_servers, "list[str]: specified licence servers"),
    "load": Fact(
        "Load index",
        LOAD,
        "int 0-10000: LoadIndex",
        "",
        {"vda_load_index_warning": 6000, "vda_load_index_error": 8500},
    ),
    "sessions": Fact(
        "Sessions and connected users",
        _sessions,
        '{"sessions": SessionCount int, "users": count of user names int}',
    ),
}

# Key order is check number order.
VDI_KEYS = (
    "name ip catalog group power ping winrm wmi unc uptime processors sockets cores memory_gb os_caption os_build "
    "is_pvs cache_type vdisk is_mcs disk_mode cache_drive cache_file nvidia_driver nvidia_licence spooler "
    "citrix_print fslogix upm wem display mtu cs_enabled cs_version cs_cid cs_tags cs_aid connection registration "
    "maintenance hosted_on vda_version users tags image last_connection site gpu"
).split()
RDS_KEYS = (
    "name ip catalog group power ping winrm wmi unc uptime cpu_percent processors sockets cores memory_percent "
    "memory_gb disk_c disk_other os_caption os_build is_pvs cache_type vdisk is_mcs disk_mode cache_drive cache_file "
    "nvidia_driver nvidia_licence rds_expired rds_grace rds_mode rds_name rds_type rds_servers spooler citrix_print "
    "fslogix upm wem cs_version cs_cid cs_tags cs_enabled cs_aid connection load registration maintenance vda_version "
    "hosted_on tags image users sessions last_connection site gpu"
).split()
IDS: dict[str, dict[str, str]] = {
    "single": {key: f"VDI-{n:02}" for n, key in enumerate(VDI_KEYS, 1)},
    "multi": {key: f"RDS-{n:02}" for n, key in enumerate(RDS_KEYS, 1)},
}


def _check(check_id: str, key: str) -> Check:
    f = FACTS[key]
    return Check(check_id, f.title, BOTH, f.judge, f.unit, f.value_doc, dict(f.thresholds))


MACHINE_CHECKS: list[Check] = [_check(i, key) for ids in IDS.values() for key, i in ids.items()]
