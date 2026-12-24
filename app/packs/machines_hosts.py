"""Connects to machines and reports what was read on them."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from itertools import batched
from typing import Any

from app.context import Context
from app.models import RemoteError
from app.packs import machines_ctxsession, machines_probe
from app.packs.machines_inventory import Inventory, Row, as_list
from app.packs.machines_rules import FACTS, IDS, LICENCE_BAD, LICENCE_GOOD, NOT_INSTALLED, listed, running

SCRIPT = "machines_vda"
TIMEOUT = 120
CHUNK = 64
CONNECTABLE = ("", "on", "unknown", "unmanaged")
# The script reached the machine, so remote management works even though the script failed.
CONNECTED_KINDS = ("script", "missing_tool")
PVS_WITH_CACHE_FILE = (9, 12)
PVS_WITH_LOCAL_CACHE = (4, 8, 9, 12)
GPU_TYPES = {0: "Unknown", 1: "GeForce", 2: "Quadro", 3: "NVS", 4: "Tesla"}
DISK_MODES = {"S": "Standard", "P": "Private"}

PERSONALITY = ("is_pvs", "cache_type", "vdisk", "is_mcs", "disk_mode")
CACHE = ("cache_drive", "cache_file")
NVIDIA = ("nvidia_driver", "nvidia_licence", "gpu")
CROWDSTRIKE = ("cs_enabled", "cs_version", "cs_cid", "cs_tags", "cs_aid")
RDS_LICENSING = ("rds_expired", "rds_grace", "rds_mode", "rds_name", "rds_type", "rds_servers")
READ_ON_HOST = (
    "uptime", "cpu_percent", "processors", "sockets", "cores", "memory_percent", "memory_gb", "disk_c", "disk_other",
    "os_caption", "os_build", *PERSONALITY, *CACHE, *NVIDIA, "spooler", "citrix_print", "fslogix", "upm", "wem",
    "display", "mtu", *CROWDSTRIKE, *RDS_LICENSING,
)  # fmt: skip
HOST_KEYS = ("ping", "winrm", "wmi", "unc", "connection", *READ_ON_HOST)


def drive_letter(value: Any) -> str | None:
    found = re.fullmatch(r"\s*([A-Za-z]):?\\?\s*", str(value))
    return found.group(1).upper() if found else None


@dataclass(frozen=True)
class Options:
    family: str
    data_drives: tuple[str, ...]
    cache_drive: str | None
    wem_minutes: int

    @classmethod
    def read(cls, ctx: Context, family: str) -> Options:
        chosen = listed(ctx.threshold("vda_data_drives", FACTS["disk_other"].thresholds["vda_data_drives"]))
        letters = {name: drive_letter(name) for name in chosen}
        if bad := [name for name, letter in letters.items() if letter is None]:
            ctx.progress(f"Not a drive letter, so not checked: {', '.join(bad)}")
        drives = dict.fromkeys(d for d in letters.values() if d and d != "C")
        cache = drive_letter(ctx.threshold("vda_write_cache_drive", "D"))
        return cls(family, tuple(drives), cache, int(ctx.threshold("vda_wem_registration_minutes", 30)))

    def params(self) -> dict[str, Any]:
        multi = self.family == "multi"
        return {
            "multi": multi,
            "drives": ["C", *self.data_drives] if multi else [],
            "cache_drive": self.cache_drive or "",
            "wem_minutes": self.wem_minutes,
        }


class Report:
    """Reports facts about one machine by key. Keys the family has no check for are left out."""

    def __init__(self, ctx: Context, options: Options, entity: str) -> None:
        self.ctx = ctx
        self.entity = entity
        self._ids = IDS[options.family]
        self._drives = options.data_drives

    def _targets(self, keys: str | Iterable[str]) -> Iterable[tuple[str, str]]:
        for key in [keys] if isinstance(keys, str) else keys:
            if key not in self._ids:
                continue
            if key == "disk_c":
                yield self._ids[key], f"{self.entity}|C:"
            elif key == "disk_other" and self._drives:
                yield from ((self._ids[key], f"{self.entity}|{drive}:") for drive in self._drives)
            else:
                yield self._ids[key], self.entity

    def ok(self, key: str, value: Any) -> None:
        if key in self._ids:
            self.ctx.observe(self._ids[key], self.entity, value)

    def failed(self, keys: str | Iterable[str], reason: str | Exception) -> None:
        for check, entity in self._targets(keys):
            self.ctx.failed(check, entity, reason)

    def na(self, keys: str | Iterable[str], reason: str) -> None:
        for check, entity in self._targets(keys):
            self.ctx.na(check, entity, reason)

    def drive(self, key: str, letter: str, reading: Any) -> None:
        if key not in self._ids:
            return
        check, entity = self._ids[key], f"{self.entity}|{letter}:"
        if isinstance(reading, RemoteError):
            self.ctx.failed(check, entity, reading)
        elif not reading["present"]:
            self.ctx.failed(check, entity, f"There is no fixed drive {letter}:")
        else:
            self.ctx.observe(check, entity, reading["free_percent"])


class Readings:
    """The rows of one machine. A reading is its value, or a RemoteError that says why there is none."""

    def __init__(self, rows: list[Row]) -> None:
        self._rows = {row.get("key"): row for row in rows}

    def get(self, key: str) -> Any:
        row = self._rows.get(key)
        if row is None:
            return RemoteError("protocol", f"The machine did not report {key}")
        if "error" in row:
            return RemoteError("script", row["error"] or "The reading failed")
        if row.get("value") is None:
            return RemoteError("script", "The machine returned no value")
        return row["value"]


@dataclass
class Visit:
    """What one machine answered. Each part is its answer or a RemoteError; None means it was not tried."""

    ping: float | RemoteError
    rows: Readings | RemoteError
    share: bool | RemoteError
    sessions: list[machines_ctxsession.SessionText] | RemoteError | None = None


# Account safety ------------------------------------------------------------
@dataclass
class Account:
    """The password goes to one machine at a time until one accepts it, so it cannot lock the account."""

    proven: bool
    refused: str = ""


def account(ctx: Context) -> Account:
    # On-premises the controller has accepted it already. A cloud site has no controller to prove it.
    return ctx.cached("machines:account", lambda: Account(proven=ctx.site.kind == "onprem"))


def _attempt(fn: Any, *args: Any) -> Any:
    try:
        return fn(*args)
    except RemoteError as err:
        return err


def is_auth(result: Any) -> bool:
    return isinstance(result, RemoteError) and result.kind == "auth"


def visit(ctx: Context, machine: Row, options: Options) -> Visit:
    host = machine["dns_name"]
    pinged = _attempt(machines_probe.ping, host)
    rows = _attempt(ctx.ps.run, host, SCRIPT, options.params(), TIMEOUT)
    if is_auth(rows):
        skipped = RemoteError("auth", "Not tried: the machine refused the account over remote management")
        return Visit(pinged, rows, skipped)
    shared = _attempt(machines_probe.share, ctx, host)
    found = Visit(
        pinged, rows if isinstance(rows, RemoteError) else Readings(rows), True if shared is None else shared
    )
    if options.family == "single" and machine.get("session_user") and not isinstance(rows, RemoteError):
        found.sessions = _attempt(machines_ctxsession.read_host, ctx, host)
    return found


def visit_all(ctx: Context, machines: list[Row], options: Options, inv: Inventory) -> None:
    gate = account(ctx)
    waiting = list(machines)
    done = 0

    def finish(machine: Row, result: Visit | RemoteError) -> None:
        nonlocal done
        done += 1
        report_visit(Report(ctx, options, machine["entity"]), machine, result, options, inv)

    while waiting and not gate.proven and not gate.refused:
        ctx.check_cancelled()
        machine = waiting.pop(0)
        result = visit(ctx, machine, options)
        if is_auth(result.rows) or is_auth(result.share):
            gate.refused = machine["dns_name"]
        elif not isinstance(result.rows, RemoteError) or result.share is True:
            gate.proven = True
        finish(machine, result)
    if gate.refused:
        reason = f"Not tried: {gate.refused} refused the account, and more tries could lock it"
        for machine in waiting:
            Report(ctx, options, machine["entity"]).failed(HOST_KEYS, reason)
        return
    for chunk in batched(waiting, CHUNK):
        for machine, result in ctx.map(lambda m: visit(ctx, m, options), chunk):
            finish(machine, result)
        ctx.progress(f"Read {done} of {len(machines)} machines")


# Which machines are connected to -------------------------------------------
def excluded(ctx: Context, machine: Row) -> bool:
    dns = str(machine.get("dns_name") or "")
    names = {dns, dns.split(".")[0], str(machine.get("machine_name") or "").rsplit("\\", 1)[-1]}
    patterns = [str(p).strip().casefold() for p in ctx.site.get("exclusions") or [] if str(p).strip()]
    return any(fnmatchcase(name.casefold(), pattern) for name in names if name for pattern in patterns)


def not_contacted(ctx: Context, machine: Row) -> str:
    """Why a machine is left alone on purpose, or ""."""
    if ctx.windows is None:
        return "No Windows account is set, so machines are not read"
    if excluded(ctx, machine):
        return "The machine is on the exclusion list"
    state = str(machine.get("power_state") or "")
    return "" if state.casefold() in CONNECTABLE else f"The machine is {state.casefold()}"


def limit_reason(limit: int, total: int, things: str) -> str:
    return (
        f"Not read: {total} {things} are over the limit of {limit} for each run. "
        "Raise the machine limit in the site settings to read them all"
    )


def collect_hosts(ctx: Context, machines: list[Row], options: Options, inv: Inventory) -> None:
    chosen = []
    for machine in machines:
        report = Report(ctx, options, machine["entity"])
        if reason := not_contacted(ctx, machine):
            report.na(HOST_KEYS, reason)
        elif not machine.get("dns_name"):
            report.failed(HOST_KEYS, "The machine has no DNS name in Citrix, so it was not contacted")
        else:
            chosen.append(machine)
    chosen.sort(key=lambda m: m["entity"].casefold())
    limit = int(ctx.site.get("max_machines"))
    if len(chosen) > limit:
        reason = limit_reason(limit, len(chosen), "machines")
        ctx.progress(f"Over the machine limit: {limit} of {len(chosen)} machines are read")
        for machine in chosen[limit:]:
            Report(ctx, options, machine["entity"]).failed(HOST_KEYS, reason)
    visit_all(ctx, chosen[:limit], options, inv)


# Reporting one visit -------------------------------------------------------
def report_visit(
    report: Report, machine: Row, result: Visit | RemoteError, options: Options, inv: Inventory
) -> None:
    if isinstance(result, RemoteError):
        report.failed(HOST_KEYS, result)
        return
    _give(report, "ping", result.ping)
    opened = not isinstance(result.share, RemoteError)
    if is_auth(result.rows):
        report.failed("unc", result.share if isinstance(result.share, RemoteError) else "Not tried")
    else:
        report.ok("unc", {"ok": opened, "detail": "" if opened else str(result.share)})
    if isinstance(result.rows, RemoteError):
        reached = result.rows.kind in CONNECTED_KINDS
        tested = {"ok": reached, "detail": "" if reached else str(result.rows)}
        report.ok("winrm", tested)
        report.ok("connection", tested)
        report.failed(("wmi", *READ_ON_HOST), result.rows)
        return
    report.ok("winrm", {"ok": True, "detail": ""})
    report.ok("connection", {"ok": True, "detail": ""})
    rows = result.rows
    wmi = rows.get("wmi")
    failed = isinstance(wmi, RemoteError)
    report.ok("wmi", {"ok": not failed, "detail": str(wmi) if failed else ""})
    _basics(report, rows)
    _drives(report, rows, options)
    _provisioning(report, rows, machine, options, inv)
    _nvidia(report, rows)
    _services(report, rows)
    _crowdstrike(report, rows)
    _session(report, rows, machine, result, inv)
    if options.family == "multi":
        _rds(report, rows)


def _give(report: Report, key: str, reading: Any) -> None:
    if isinstance(reading, RemoteError):
        report.failed(key, reading)
    else:
        report.ok(key, reading)


def _basics(report: Report, rows: Readings) -> None:
    for key, name in {
        "uptime": "uptime_days",
        "memory_gb": "memory_gb",
        "os_caption": "os_caption",
        "os_build": "os_build",
        "cpu_percent": "cpu_percent",
        "memory_percent": "memory_percent",
    }.items():
        _give(report, key, rows.get(name))
    cpu = rows.get("cpu")
    if isinstance(cpu, RemoteError):
        report.failed(("processors", "sockets", "cores"), cpu)
        return
    report.ok("processors", cpu.get("logical"))
    report.ok("sockets", cpu.get("sockets"))
    report.ok("cores", as_list(cpu.get("cores")) or None)


def _drives(report: Report, rows: Readings, options: Options) -> None:
    report.drive("disk_c", "C", rows.get("disk_C"))
    for letter in options.data_drives:
        report.drive("disk_other", letter, rows.get(f"disk_{letter}"))
    if not options.data_drives:
        report.na("disk_other", "No other drives are set to be checked")


# Provisioning and write cache ----------------------------------------------
def _cache_number(personality: Row) -> int | None:
    text = str(personality.get("cache_type")).strip()
    return int(text) if text.isdecimal() else None


def _provisioning(report: Report, rows: Readings, machine: Row, options: Options, inv: Inventory) -> None:
    found = rows.get("personality")
    if isinstance(found, RemoteError):
        report.failed(PERSONALITY, found)
    else:
        _personality(report, found)
    kind = cache_kind(found, machine, inv)
    if isinstance(kind, RemoteError):
        report.failed(CACHE, kind)
    elif not kind:
        report.na(CACHE, "No local write cache is expected on this machine")
    elif options.cache_drive is None:
        report.failed(CACHE, "The write cache drive setting must be one letter")
    else:
        drive = rows.get("wc_drive")
        if not isinstance(drive, RemoteError):
            drive = {name: drive.get(name) for name in ("drive", "present", "label", "free_percent")}
        _give(report, "cache_drive", drive)
        _cache_file(report, rows, kind)


def _personality(report: Report, found: Row) -> None:
    is_pvs = found.get("cache_type") is not None
    report.ok("is_pvs", is_pvs)
    report.ok("is_mcs", bool(found.get("is_mcs")) and not is_pvs)
    if not is_pvs:
        report.na("cache_type", "The machine is not provisioned by PVS")
    elif (number := _cache_number(found)) is None:
        report.failed("cache_type", f"The write cache type is not a number: {found['cache_type']}")
    else:
        report.ok("cache_type", number)
    mode = found.get("disk_mode")
    for key, value in {
        "vdisk": found.get("disk_name"),
        "disk_mode": DISK_MODES.get(str(mode).upper(), mode),
    }.items():
        if value:
            report.ok(key, value)
        else:
            report.na(key, "The machine has no personality file that names one")


def cache_kind(personality: Any, machine: Row, inv: Inventory) -> str | RemoteError:
    """Which local write cache a machine should have: "pvs", "pvs_block" (no file), "mcs" or ""."""
    if isinstance(personality, RemoteError):
        if str(machine.get("provisioning_type")).upper() != "MCS":
            return RemoteError("script", f"It is not known if a write cache is expected: {personality}")
    elif personality.get("cache_type") is not None:
        number = _cache_number(personality)
        if number is None:
            return RemoteError(
                "script", "It is not known if a write cache is expected: the type is not a number"
            )
        if number not in PVS_WITH_LOCAL_CACHE:
            return ""
        return "pvs" if number in PVS_WITH_CACHE_FILE else "pvs_block"
    name = machine.get("catalog")
    if not name:
        return ""
    catalog = inv.catalogs.get(name) or {}
    expected = catalog.get("write_back_cache")
    if expected is None:
        why = catalog.get("error") or inv.errors.get("catalogs") or "Citrix did not describe the catalog"
        return RemoteError("script", f"It is not known if a write cache is expected: {why}")
    return "mcs" if expected else ""


def _cache_file(report: Report, rows: Readings, kind: str) -> None:
    if kind == "pvs_block":
        report.na("cache_file", "This PVS write cache type does not use a .vhdx file")
        return
    name = "vdiskdif.vhdx" if kind == "pvs" else "mcsdif.vhdx"
    files = rows.get("wc_files")
    if isinstance(files, RemoteError):
        report.failed("cache_file", files)
    elif files.get(name) is None:
        report.failed("cache_file", f"{name} was not found on the write cache drive")
    else:
        report.ok("cache_file", {"kind": kind, "size_gb": round(files[name] / 1024**3, 2)})


# NVIDIA --------------------------------------------------------------------
def driver_version(text: str) -> str:
    """The provider packs 551.61 as 5516100."""
    found = re.search(r"verDisplayDriver\s*=\s*(\d+)", text) or re.fullmatch(r"\s*(\d+)\s*", text)
    if not found:
        return text.strip()
    digits = found.group(1)
    if not 5 <= len(digits) <= 8:
        return digits
    whole = 4 if len(digits) == 8 else 3
    return f"{digits[:whole]}.{digits[whole : whole + 2]}"


def _named(values: Any) -> list[str]:
    return [
        str(v).strip() for v in as_list(values) if str(v or "").strip() and str(v).strip().upper() != "N/A"
    ]


def _gpu(raw: Row) -> Row:
    statuses = as_list(raw.get("statuses"))
    products = _named(raw.get("products"))
    return {
        "name": raw.get("name") or "",
        "type": GPU_TYPES.get(raw.get("type"), str(raw.get("type"))),  # type: ignore[arg-type]
        "features": [feature.split("_", 1)[-1] for feature in _named(raw.get("features"))],
        "products": products,
        "licensed": all(str(s) == "1" for s in statuses) if statuses else None,
    }


def _nvidia(report: Report, rows: Readings) -> None:
    found = rows.get("nvidia")
    if isinstance(found, RemoteError):
        report.failed(NVIDIA, found)
        return
    if not found["present"]:
        report.na(NVIDIA, "No NVIDIA software is installed")
        return
    gpus = [_gpu(raw) for raw in as_list(found.get("gpus"))]
    driver = driver_version(str(found.get("driver") or ""))
    server = str(found.get("license_server") or "")
    if server.upper() == "N/A":
        server = "Client configuration token"
    elif server and found.get("license_port"):
        server = f"{server}:{found['license_port']}"
    report.ok("nvidia_driver", driver or None)
    report.ok("gpu", {"gpus": gpus, "driver": driver, "license_server": server})
    if not any(gpu["products"] for gpu in gpus):
        report.na("nvidia_licence", "The GPU has no product that needs a licence")
        return
    log = rows.get("nvidia_log")
    if isinstance(log, RemoteError):
        report.failed("nvidia_licence", log)
    elif not log["found"]:
        report.failed("nvidia_licence", "The NVIDIA log file was not found")
    else:
        report.ok("nvidia_licence", latest_licence_event(as_list(log.get("lines"))))


def latest_licence_event(lines: list[str]) -> str:
    known = (*LICENCE_GOOD, *LICENCE_BAD)
    return next((ln.strip() for ln in reversed(lines) if any(k in ln.casefold() for k in known)), "")


# Services ------------------------------------------------------------------
def _services(report: Report, rows: Readings) -> None:
    services = rows.get("services")
    if isinstance(services, RemoteError):
        report.failed(("spooler", "citrix_print", "fslogix", "upm", "wem"), services)
        return
    for key, name in {"spooler": "Spooler", "citrix_print": "cpsvc"}.items():
        _give(report, key, _state(services, name))
    _fslogix(report, rows, services)
    _upm(report, rows, services)
    _wem(report, rows, services)


def _state(services: Row, name: str) -> str | RemoteError:
    if name not in services:
        return RemoteError("protocol", f"The machine did not report the {name} service")
    return services[name]["state"] if services[name] else NOT_INSTALLED


def _fslogix(report: Report, rows: Readings, services: Row) -> None:
    states = {name: _state(services, name) for name in ("frxsvc", "frxccds")}
    settings = rows.get("fslogix")
    if problem := next((s for s in states.values() if isinstance(s, RemoteError)), None):
        report.failed("fslogix", problem)
        return
    if all(state == NOT_INSTALLED for state in states.values()):
        settings = {}
    if isinstance(settings, RemoteError):
        report.failed("fslogix", settings)
        return
    report.ok(
        "fslogix",
        {
            "services": states,
            "enabled": settings.get("enabled"),
            "office_enabled": settings.get("office_enabled"),
            "locations": as_list(settings.get("locations")),
        },
    )


def _upm(report: Report, rows: Readings, services: Row) -> None:
    state = _state(services, "ctxProfile")
    settings = {} if state == NOT_INSTALLED else rows.get("upm")
    if problem := next((x for x in (state, settings) if isinstance(x, RemoteError)), None):
        report.failed("upm", problem)
        return
    report.ok(
        "upm", {"service": state, "active": settings.get("active"), "source": settings.get("source") or ""}
    )


def _wem(report: Report, rows: Readings, services: Row) -> None:
    names = ("WemAgentSvc", "WemLogonSvc")
    if problem := next((s for n in names if isinstance(s := _state(services, n), RemoteError)), None):
        report.failed("wem", problem)
        return
    found = {
        n: {"state": _state(services, n), "start": (services[n] or {}).get("start") or ""} for n in names
    }
    registration = rows.get("wem_registration")
    if isinstance(registration, RemoteError):
        if all(running(s["state"]) for s in found.values()):
            report.failed("wem", registration)
            return
        registration = {"registered": None}
    report.ok(
        "wem",
        {
            "services": found,
            "registered": registration.get("registered"),
            "configuration_set": registration.get("configuration_set") or "",
        },
    )


def _crowdstrike(report: Report, rows: Readings) -> None:
    services = rows.get("services")
    state = services if isinstance(services, RemoteError) else _state(services, "CSFalconService")
    if isinstance(state, RemoteError):
        report.failed(CROWDSTRIKE, state)
        return
    if state == NOT_INSTALLED:
        report.na(CROWDSTRIKE, "The CrowdStrike sensor is not installed")
        return
    driver, key = rows.get("cs_driver"), rows.get("cs_key")
    unread_key = isinstance(key, RemoteError)
    if isinstance(driver, RemoteError):
        report.failed("cs_enabled", driver)
    elif unread_key and running(state) and running(driver):
        report.failed("cs_enabled", key)
    else:
        has_id = None if unread_key else bool(key.get("aid"))
        report.ok("cs_enabled", {"service": state, "driver": driver, "has_agent_id": has_id})
    _give(report, "cs_version", rows.get("cs_version"))
    if unread_key:
        report.failed(("cs_cid", "cs_tags", "cs_aid"), key)
        return
    report.ok("cs_cid", key.get("cid") or "")
    report.ok("cs_aid", key.get("aid") or "")
    report.ok("cs_tags", _named(key.get("tags")))


# The user's session --------------------------------------------------------
def display_mode(found: Row) -> str:
    """Later matches win: older graphics modes replace Thinwire."""
    encoders = as_list(found.get("encoder"))
    mode = "Not recognised"
    if "DeepCompressionEncoder" in encoders:
        mode = "Pure H.264"
    if "DeepCompressionV2Encoder" in encoders:
        mode = "H.264 + Lossless"
    if "CompatibilityEncoder" in encoders:
        mode = "Compatibility mode (Thinwire+)"
    if "For actively changing regions" in as_list(found.get("codec")):
        mode = "Selective H.264"
    if any(str(v).casefold() == "active" for v in as_list(found.get("legacy"))):
        mode = "Legacy graphics"
    if any(str(v).casefold() == "true" for v in as_list(found.get("dcr"))):
        mode = "Desktop composition redirection"
    return mode


def _session(report: Report, rows: Readings, machine: Row, result: Visit, inv: Inventory) -> None:
    keys = ("display", "mtu")
    if "session_user" not in machine:
        report.failed(keys, "Citrix did not return session_user")
        return
    if not machine["session_user"]:
        report.na(keys, "Nobody is using the machine")
        return
    found = rows.get("display")
    _give(report, "display", found if isinstance(found, RemoteError) else display_mode(found))
    if "mtu" in IDS["single"] and result.sessions is not None:
        _mtu(report, machine, result.sessions, inv)


def _mtu(report: Report, machine: Row, texts: Any, inv: Inventory) -> None:
    if isinstance(texts, RemoteError):
        report.failed("mtu", texts)
        return
    if not texts:
        report.failed("mtu", "ctxsession listed no session on the machine")
        return
    ids = [s.get("session_id") for s in inv.sessions if s.get("machine_name") == machine.get("machine_name")]
    try:
        text = (
            texts[0] if len(texts) == 1 else machines_ctxsession.find(texts, ids[0] if ids else None, False)
        )
    except RemoteError as err:
        report.failed("mtu", err)
        return
    mtu = (text.edt.get("Reliable") or {}).get("mtu")
    if text.transport == "TCP":
        report.ok("mtu", {"transport": "TCP", "mtu": None})
    elif text.transport == "UDP" and mtu is not None:
        report.ok("mtu", {"transport": "UDP", "mtu": mtu})
    else:
        report.failed("mtu", "ctxsession did not report the EDT MTU")


# Remote Desktop licensing --------------------------------------------------
def _rds(report: Report, rows: Readings) -> None:
    caption = rows.get("os_caption")
    if isinstance(caption, RemoteError):
        report.failed(
            RDS_LICENSING, f"The Windows edition is not known, so licensing was not judged: {caption}"
        )
        return
    if not caption:
        report.failed(RDS_LICENSING, "The Windows edition is not known, so licensing was not judged")
        return
    if "multi-session" in caption.casefold():
        report.na(RDS_LICENSING, "Windows Enterprise multi-session does not use RDS licences")
        return
    expired, days = rows.get("rds_expired"), rows.get("rds_grace")
    settings, servers = rows.get("rds"), rows.get("rds_servers")
    _give(report, "rds_expired", expired)
    if isinstance(settings, RemoteError):
        report.failed(("rds_mode", "rds_name", "rds_type"), settings)
        settings = {}
    else:
        report.ok("rds_mode", settings.get("mode"))
        report.ok("rds_name", settings.get("name") or "")
        report.ok("rds_type", settings.get("type"))
    names = servers if isinstance(servers, RemoteError) else _named(servers.get("servers"))
    _give(report, "rds_servers", names)
    if settings.get("mode") == 0:
        report.na("rds_grace", "The server allows remote administration only")
    elif isinstance(days, RemoteError):
        report.failed("rds_grace", days)
    else:
        report.ok(
            "rds_grace",
            {
                "days": days,
                "expired_events": None if isinstance(expired, RemoteError) else expired,
                "licensing_type": settings.get("type"),
                "license_servers": None if isinstance(names, RemoteError) else names,
            },
        )
