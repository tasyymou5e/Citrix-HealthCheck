"""Made-up farm data and shortcuts shared by the machine tests. Holds no tests itself."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from app.models import Verdict
from app.packs.machines import CHECKS

BY_ID = {check.id: check for check in CHECKS}
CONTROLLER = "ddc1.corp.test"


def judge(check: str, value: Any, **thresholds: Any) -> Verdict:
    rule = BY_ID[check]
    return rule.judge(value, {**rule.thresholds, **thresholds})


def one(sink, check: str, entity: str):
    found = [o for o in sink.observations if o.check == check and o.entity == entity]
    assert len(found) == 1, f"{check} {entity}: {len(found)} observations"
    return found[0]


def status(sink, check: str, entity: str, **thresholds: Any) -> str:
    seen = one(sink, check, entity)
    if seen.read == "failed":
        return "unknown"
    if seen.read == "not_applicable":
        return "not_applicable"
    return judge(check, seen.value, **thresholds).status


def ago(**delta: float) -> str:
    return (datetime.now(UTC) - timedelta(**delta)).isoformat()


def machine(name: str = "vda1", kind: str = "SingleSession", **changes: Any) -> dict[str, Any]:
    row = {
        "row": "machine",
        "uid": abs(hash(name)) % 100000,
        "dns_name": f"{name}.corp.test",
        "machine_name": f"CORP\\{name}",
        "catalog": "Cat A",
        "delivery_group": "Group A",
        "power_state": "On",
        "registration_state": "Registered",
        "maintenance": False,
        "maintenance_message": None,
        "hosted_on": "hv1",
        "agent_version": "2402.0.100.1",
        "users": ["CORP\\pat"],
        "tags": ["blue"],
        "image_out_of_date": False,
        "provisioning_type": "MCS",
        "last_connection": ago(days=1),
        "load_index": 100,
        "session_count": 1,
        "session_support": kind,
        "session_user": "CORP\\pat",
    }
    return {**row, **changes}


def session(uid: int = 1, host: str = "vda1", **changes: Any) -> dict[str, Any]:
    row = {
        "row": "session",
        "uid": uid,
        "session_id": 2,
        "dns_name": f"{host}.corp.test",
        "machine_name": f"CORP\\{host}",
        "catalog": "Cat A",
        "delivery_group": "Group A",
        "user": "CORP\\pat",
        "brokering_user": "CORP\\pat",
        "state": "Active",
        "app_state": "Desktop",
        "state_changed": ago(minutes=30),
        "brokered": ago(minutes=31),
        "brokering_duration": 900,
        "establishment_duration": 5000,
        "connection_mode": "Brokered",
        "logon_in_progress": False,
        "logoff_in_progress": False,
        "client_address": "10.9.8.7",
        "protocol": "HDX",
    }
    return {**row, **changes}


def farm(*rows: dict[str, Any], write_back_cache: bool | None = False) -> list[dict[str, Any]]:
    return [
        {"row": "site", "name": "Main"},
        {"row": "catalog", "name": "Cat A", "write_back_cache": write_back_cache},
        *rows,
        {"row": "done"},
    ]


def host_values(**changes: Any) -> dict[str, Any]:
    running = {"state": "Running", "start": "Auto"}
    names = (
        "Spooler",
        "cpsvc",
        "frxsvc",
        "frxccds",
        "ctxProfile",
        "WemAgentSvc",
        "WemLogonSvc",
        "CSFalconService",
    )
    values: dict[str, Any] = {
        "wmi": True,
        "uptime_days": 3,
        "cpu": {"sockets": 1, "logical": 4, "cores": [2]},
        "memory_gb": 16.0,
        "os_caption": "Microsoft Windows Server 2022 Standard",
        "os_build": "10.0.20348",
        "personality": {"file": None},
        "wc_drive": {"drive": "D", "present": True, "label": "MCSWCDisk", "free_percent": 60},
        "wc_files": {"vdiskdif.vhdx": 5 * 1024**3, "mcsdif.vhdx": 6 * 1024**3},
        "nvidia": {"present": False},
        "nvidia_log": {"found": False, "lines": []},
        "services": {name: dict(running) for name in names},
        "fslogix": {"enabled": 1, "office_enabled": None, "locations": ["\\\\fs1\\profiles"]},
        "upm": {"active": 1, "source": "policy"},
        "wem_registration": {"registered": True, "configuration_set": "Default"},
        "cs_driver": "Running",
        "cs_key": {"aid": "AB12", "cid": "CD34", "tags": ["ward"]},
        "cs_version": "7.10.1",
        "display": {"encoder": ["DeepCompressionEncoder"], "codec": [], "legacy": [], "dcr": []},
        "cpu_percent": 20.5,
        "memory_percent": 40.0,
        "disk_C": {"present": True, "free_percent": 50.0},
        "disk_D": {"present": True, "free_percent": 44.0},
        "rds": {"mode": 1, "type": 4, "name": "Per User"},
        "rds_servers": {"servers": ["lic1"]},
        "rds_grace": 100,
        "rds_expired": 0,
    }
    return {**values, **changes}


def host_rows(errors: dict[str, str] | None = None, **changes: Any) -> list[dict[str, Any]]:
    broken = errors or {}
    return [
        {"key": key, "error": broken[key]} if key in broken else {"key": key, "value": value}
        for key, value in host_values(**changes).items()
    ]


UDP_TEXT = """
Session Id 2:
  Transport Protocols: UDP -> DTLS -> CGP -> ICA
  Local Address: 10.1.1.1:2598
  Remote Address: 10.9.8.7:51000
  Client Address: 10.9.8.7:51000
  Security Protocol: DTLS v1.2
  Security Cipher: AES-256
  Cipher Strength: 256 bits
  ICA Encryption: Basic
  Rendezvous Version: None
  HDX Direct State: Not connected
  Reducer Version: 4
  ICA Statistics:
    SentBandwidth (bps) = 1200
    LastLatency = 24
  EDT Reliable Statistics:
    Bandwidth 10.5 Mbps, RTT 24 ms, EDT MTU: 1480
  EDT Unreliable Statistics:
    Bandwidth 2 Mbps, RTT 25 ms, EDT MTU: 1400
"""

TCP_TEXT = """
Session Id 5:
  Transport Protocols: TCP -> CGP -> ICA
  Local Address: 10.1.1.1:2598
  Remote Address: 10.9.8.8:51000
  Client Address: 10.9.8.8:51000
  Security Protocol: None
  Security Cipher: None
  Cipher Strength: 0
  ICA Encryption: Basic
  Rendezvous Version: None
  HDX Direct State: Not connected
  Reducer Version: 3
  ICA Statistics:
    LastLatency = 11
"""


def ctx_rows(text: str) -> list[dict[str, Any]]:
    return [{"key": "ctxsession", "value": {"text": text}}]
