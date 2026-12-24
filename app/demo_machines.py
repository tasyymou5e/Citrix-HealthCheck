"""Made-up values for the virtual desktops, the shared hosts and the sessions on them."""

from __future__ import annotations

from typing import Any

from app.context import Context
from app.demo_site import (
    LICENCE_SERVER,
    LONG_RUNNING,
    OUTDATED,
    PAUSED,
    SITE_NAME,
    SLOW_DISK,
    VDA_VERSION,
    Hospital,
    Machine,
)
from app.packs import machines_rules, machines_sessions

NO_ANSWER = "The machine did not answer"
ANSWERED = {"ok": True, "detail": ""}
SILENT = {"ok": False, "detail": NO_ANSWER}
SESSIONS = "All sessions"
NOT_INSTALLED = "Not installed"
# Facts that Citrix knows about a machine even when the machine is lost.
FROM_CITRIX = frozenset(
    "name ip catalog group power is_pvs is_mcs image registration maintenance vda_version hosted_on tags users "
    "sessions load last_connection site".split()
)
FROM_NETWORK = frozenset(("ping", "winrm", "wmi", "unc", "connection"))
PVS_ONLY = frozenset(("cache_type", "vdisk"))
MCS_ONLY = frozenset(("image",))


def vda_single(ctx: Context, h: Hospital) -> None:
    for machine in h.machines:
        if not machine.group.multi:
            _report(ctx, h, machine, machines_rules.IDS["single"])


def vda_multi(ctx: Context, h: Hospital) -> None:
    for machine in h.machines:
        if machine.group.multi:
            _report(ctx, h, machine, machines_rules.IDS["multi"])


def _report(ctx: Context, h: Hospital, machine: Machine, ids: dict[str, str]) -> None:
    values = _values(h, machine)
    name = machine.dns
    for fact, check in ids.items():
        if fact in ("disk_c", "disk_other"):
            drive = "C:" if fact == "disk_c" else "D:"
            ctx.observe(check, f"{name}|{drive}", values[fact])
        elif fact in PVS_ONLY and not machine.group.pvs:
            ctx.na(check, name, "This machine does not use PVS")
        elif fact in MCS_ONLY and machine.group.pvs:
            ctx.na(check, name, "This machine does not use Machine Creation Services")
        elif machine.lost and fact not in FROM_CITRIX | FROM_NETWORK:
            ctx.failed(check, name, NO_ANSWER)
        elif machine.lost and fact == "ping":
            ctx.failed(check, name, "No reply to ping")
        else:
            ctx.observe(check, name, values[fact])


def _values(h: Hospital, machine: Machine) -> dict[str, Any]:
    return _citrix(h, machine) | _windows(h, machine) | _agents(h, machine)


def _citrix(h: Hospital, m: Machine) -> dict[str, Any]:
    group, pick = m.group, h.rng("citrix", m.short)
    busy = 8420 if m.short == LONG_RUNNING else 7150 if m.short == SLOW_DISK else pick.randrange(1900, 4800)
    people = [p.name for p in h.people if p.machine is m]
    days = 34.5 if m.short == "SAMPLE-VDI-C06" else round(pick.uniform(0.2, 2.8), 2)
    reached = SILENT if m.lost else ANSWERED
    state = {"registration": "Unregistered" if m.lost else "Registered", "power": "On"}
    paused = {"on": True, "user": "SAMPLE\\sample.admin1", "message": "", "note": "Screen replacement"}
    return {
        "name": m.dns,
        "ip": [m.ip],
        "catalog": group.catalog,
        "group": group.name,
        "power": "On",
        "ping": round(pick.uniform(0.4, 2.2), 1),
        "winrm": reached,
        "wmi": reached,
        "unc": reached,
        "connection": reached,
        "is_pvs": group.pvs,
        "is_mcs": not group.pvs,
        "registration": state,
        "maintenance": paused
        if m.short == PAUSED
        else {"on": False, "user": None, "message": "", "note": ""},
        "vda_version": {"version": VDA_VERSION} | state,
        "hosted_on": m.host,
        "users": people[:12] if group.multi else list(m.users),
        "sessions": {"sessions": len(people), "users": len(people)},
        "load": busy,
        "tags": ["SAMPLE-Epic"] if group.code == "E" else ["SAMPLE-Pilot"] if m.number == 1 else [],
        "image": {"out_of_date": m.short == OUTDATED, "power": "On"},
        "last_connection": {"last": h.ago(days), "days_ago": days},
        "site": SITE_NAME,
    }


def _windows(h: Hospital, m: Machine) -> dict[str, Any]:
    group, pick = m.group, h.rng("windows", m.short)
    multi = group.multi
    cache_gb = 24.6 if m.short == "SAMPLE-RDS-E02" else round(pick.uniform(1.2, 9.5), 2)
    return {
        "uptime": 25 if m.short == LONG_RUNNING else pick.randrange(1, 7),
        "cpu_percent": 81.4 if m.short == LONG_RUNNING else round(pick.uniform(18, 58), 1),
        "memory_percent": round(pick.uniform(41, 69), 1),
        "processors": 8 if multi else 4,
        "sockets": 2 if multi else 1,
        "cores": [4, 4] if multi else [4],
        "memory_gb": 64 if multi else 8,
        "disk_c": round(pick.uniform(31, 58), 1),
        "disk_other": 12.8 if m.short == SLOW_DISK else round(pick.uniform(44, 78), 1),
        "os_caption": "Microsoft Windows Server 2022 Datacenter"
        if multi
        else "Microsoft Windows 11 Enterprise",
        "os_build": "10.0.20348" if multi else "10.0.22631",
        "spooler": "Running",
        "citrix_print": "Running",
        "display": "1920x1080",
        "mtu": {"transport": "UDP", "mtu": 1480}
        if pick.random() < 0.8
        else {"transport": "TCP", "mtu": None},
        "rds_expired": 0,
        "rds_grace": {
            "days": 0,
            "expired_events": 0,
            "licensing_type": 4,
            "license_servers": [LICENCE_SERVER],
        },
        "rds_mode": 1,
        "rds_name": "Per User",
        "rds_type": 4,
        "rds_servers": [LICENCE_SERVER],
        "cache_type": 9,
        "vdisk": "SAMPLE-WARD-W11" if group.code == "W" else "SAMPLE-EPIC-2022",
        "disk_mode": "Standard",
        "cache_drive": {
            "drive": "D",
            "present": True,
            "label": "WCDisk" if group.pvs else "MCSWCDisk",
            "free_percent": round(pick.uniform(46, 82), 1),
        },
        "cache_file": {"kind": "pvs" if group.pvs else "mcs", "size_gb": cache_gb},
    }


def _agents(h: Hospital, m: Machine) -> dict[str, Any]:
    pick, office = h.rng("agents", m.short), m.group.code in "CO"
    return {
        "nvidia_driver": "553.62",
        "nvidia_licence": "License acquired successfully",
        "gpu": {
            "gpus": [
                {
                    "name": "NVIDIA A16-2Q",
                    "type": "Virtual GPU",
                    "features": "Sample virtual workstation",
                    "products": "NVIDIA RTX Virtual Workstation",
                    "licensed": True,
                }
            ],
            "driver": "553.62",
            "license_server": "sample-nls01.sample.example",
        },
        "fslogix": {
            "services": dict.fromkeys(("frxsvc", "frxccds"), "Running" if office else NOT_INSTALLED),
            "enabled": 1 if office else None,
            "office_enabled": 0 if office else None,
            "locations": ["\\\\SAMPLE-FS01\\fslogix$"] if office else [],
        },
        "upm": {"service": "Running", "active": 0 if office else 1, "source": "policy"},
        "wem": {
            "services": {
                "WemAgentSvc": {"state": "Running", "start": "Automatic"},
                "WemLogonSvc": {"state": "Running", "start": "Automatic"},
            },
            "registered": True,
            "configuration_set": "SAMPLE-SET",
        },
        "cs_enabled": {"service": "Running", "driver": "Running", "has_agent_id": True},
        "cs_version": "7.29.20108.0",
        "cs_cid": "5a3b1e" * 5 + "00",
        "cs_tags": ["SampleDesktops" if not m.group.multi else "SampleHosts"],
        "cs_aid": f"{pick.getrandbits(128):032x}",
    }


# Sessions --------------------------------------------------------------------
def _facts(user: str, state: str, changed: float, brokered: float, **other: Any) -> dict[str, Any]:
    return {
        "state": state,
        "app_state": "Active",
        "user": user,
        "brokering_user": user,
        "connection_mode": "Brokered",
        "logon_in_progress": False,
        "hours_since_change": changed,
        "hours_since_brokering": brokered,
        "brokering_duration_ms": 640,
        "establishment_duration_ms": 5200,
    } | other


def stuck(ctx: Context, h: Hospital) -> None:
    """A disconnected session, one that hangs at sign-in, and one that has been in use for a long time."""
    machines = {m.short: m for m in h.machines}
    listed = {
        9101: ("SAMPLE-RDS-O02", _facts("SAMPLE\\sample.user61", "Disconnected", 11.3, 12.1)),
        9102: (
            "SAMPLE-RDS-O01",
            _facts(
                "",
                "Connected",
                0.6,
                0.6,
                app_state="PreLogon",
                brokering_user="SAMPLE\\sample.user64",
                logon_in_progress=True,
                establishment_duration_ms=None,
            ),
        ),
        9103: ("SAMPLE-RDS-E01", _facts("SAMPLE\\sample.user38", "Active", 9.2, 9.2)),
    }
    for rule in machines_sessions.RULES:
        found = {
            uid: facts for uid, (_m, facts) in listed.items() if machines_sessions.matches(rule, facts, {})
        }
        for uid, facts in found.items():
            ctx.observe(rule, str(uid), facts)
        if not found:
            ctx.observe(rule, SESSIONS, {"sessions_checked": len(h.people)})
    for uid, (short, facts) in listed.items():
        _session_details(ctx, str(uid), machines[short], facts)


def _session_details(ctx: Context, uid: str, machine: Machine, facts: dict[str, Any]) -> None:
    known = facts | {
        "catalog": machine.group.catalog,
        "delivery_group": machine.group.name,
        "client_address": f"203.0.113.{int(uid) - 9000}",
        "protocol": "HDX",
        "logoff_in_progress": False,
    }
    ctx.observe("STK-07", uid, machine.dns)
    ctx.observe("STK-10", uid, {"user": facts["user"], "brokering_user": facts["brokering_user"]})
    ctx.observe("STK-13", uid, facts)
    ctx.observe("STK-19", uid, SITE_NAME)
    for check, field in (machines_sessions.TEXT_DETAILS | machines_sessions.FLAG_DETAILS).items():
        ctx.observe(check, uid, known[field])


def protocol(ctx: Context, h: Hospital) -> None:
    shown = [p for p in h.people if not p.machine.lost][::4]
    for uid, person in enumerate(shown, 9200):
        entity, pick, udp = str(uid), h.rng("ica", person.name), person.place != "remote"
        client = person.address
        values: dict[str, Any] = {
            "ICA-01": pick.randrange(1, 9),
            "ICA-02": {
                "transport": "UDP" if udp else "TCP",
                "local_address": f"{person.machine.ip}:2598",
                "remote_address": f"[{client}]:52311" if ":" in client else f"{client}:52311",
                "client_address": client,
            },
            "ICA-03": {
                "protocol": "DTLS 1.2",
                "cipher": "AES-GCM",
                "strength": "256",
                "ica_encryption": "Basic",
            },
            "ICA-04": {"Bandwidth used": f"{pick.randrange(180, 2400)} kbps", "Packet loss": "0 %"},
            "ICA-06": "Edt" if udp else "Tcp",
            "ICA-07": "Active",
            "ICA-08": "2402.0.100",
        }
        for check, value in values.items():
            ctx.observe(check, entity, value)
        if udp:
            channels = {
                name: {
                    "bandwidth": f"{pick.randrange(80, 960)} kbps",
                    "rtt": f"{pick.randrange(18, 60)} ms",
                    "mtu": 1480,
                }
                for name in ("CTXGFX", "CTXCAM")
            }
            ctx.observe("ICA-05", entity, channels)
        else:
            ctx.na("ICA-05", entity, "The session uses TCP")
