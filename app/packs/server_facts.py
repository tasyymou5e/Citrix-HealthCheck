"""Readings every Windows server gives: address, ping, load, memory, disks, uptime, services and similar.

    collect_server_facts(ctx, servers, services, mapping)

* `servers`: the names to read, exactly as entered for the site. Each name is the entity of its results.
* `services`: name patterns such as ("Citrix*", "W3SVC*") for the fact "services". Pass () without that fact.
* `mapping`: {fact name: check ID to report it as}. Only the facts named here are read.

Every server gives a result for every mapped check. A server that does not answer gives a failed reading with
the reason. On a site without a Windows account the readings that need one are not applicable.

Facts read from the app itself, without an account:
    ipv4                list of str, the IPv4 addresses the name resolves to
    ping                "Success". No reply is a failed reading, because a firewall may simply drop pings
    xdping              str, the first line of the broker's answer on port 80, "HTTP/1.1 100 Continue" when
                        well; otherwise "No answer", "Connection refused" or "Connection closed"

Facts read on the server over WinRM (app/remote/server_facts.ps1). Numbers are rounded down to 2 decimals:
    cpu                 number, percent, average of 5 samples 1 second apart
    logical_processors  int
    sockets             int
    cores_per_socket    int, physical cores in one processor
    memory_percent      number, percent of memory in use
    memory_gb           number, installed memory in GB
    disks               number, percent free. One result per fixed drive with entity "server|D:"
    os_caption          str, for example "Microsoft Windows Server 2022 Standard"
    os_build            str, for example "10.0.20348"
    uptime              number, days since Windows started
    services            {service name: state} of the services that match `services` and start automatically,
                        for example {"CitrixBrokerService": "Running"}; {} when none match
    service:<name>      str, the state of one service whatever its start type: "Running", "Stopped", ...
                        A service that is not installed is a failed reading. Example "service:SoapServer"
    event_log           {"hours": 24, "count": int, "limit_reached": bool, "top_sources": {source: int}},
                        critical and error events in the System log
    crowdstrike         {"service": state, "driver": state, "agent_id": bool}
    crowdstrike_tags, crowdstrike_version, crowdstrike_cid, crowdstrike_aid
                        str, "" when the sensor has none. All five are not applicable without the sensor
"""

from __future__ import annotations

import logging
import os
import socket
import struct
import time
from collections.abc import Iterable, Mapping
from typing import Any

from app.connect.winrm import valid_host
from app.context import Context
from app.logs import timed
from app.models import RemoteError

log = logging.getLogger("citrix_health.probe")
NO_VALUE = "The server returned no value"
NO_ACCOUNT = "Needs a Windows account, and none was given for this run"
NAME_NOT_FOUND = "The server name could not be found"
EVENT_HOURS = 24
SCRIPT_SECONDS = 240

LOCAL_FACTS = ("ipv4", "ping", "xdping")
GROUP_OF = {
    "cpu": "cpu",
    "logical_processors": "processors",
    "sockets": "processors",
    "cores_per_socket": "processors",
    "memory_percent": "system",
    "os_caption": "system",
    "os_build": "system",
    "uptime": "system",
    "memory_gb": "memory_gb",
    "disks": "disks",
    "services": "services",
    "event_log": "event_log",
    "crowdstrike": "crowdstrike",
    "crowdstrike_tags": "crowdstrike",
    "crowdstrike_version": "crowdstrike",
    "crowdstrike_cid": "crowdstrike",
    "crowdstrike_aid": "crowdstrike",
}
REGISTRY_FACTS = {
    "crowdstrike_tags": "tags",
    "crowdstrike_cid": "customer_id",
    "crowdstrike_aid": "agent_id",
}
Reading = dict[str, Any]


# Read by the app itself ------------------------------------------------------
def addresses(host: str) -> list[str]:
    try:
        found = socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)
    except (OSError, UnicodeError) as err:
        raise RemoteError("unreachable", NAME_NOT_FOUND) from err
    return sorted({str(entry[4][0]) for entry in found})


def _checksum(data: bytes) -> int:
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    total = (total >> 16) + (total & 0xFFFF)
    return ~(total + (total >> 16)) & 0xFFFF


def _echo(sock: socket.socket, address: str, number: int, seconds: float) -> bool:
    """Send one ping and wait for its own answer."""
    body = os.urandom(16)
    head = struct.pack("!BBHHH", 8, 0, 0, 0, number)
    head = struct.pack("!BBHHH", 8, 0, _checksum(head + body), 0, number)
    sock.sendto(head + body, (address, 0))
    deadline = time.monotonic() + seconds
    while (left := deadline - time.monotonic()) > 0:
        sock.settimeout(left)
        answer = sock.recv(1024)
        if answer[:1] == b"\0" and answer[8:24] == body:
            return True
    return False


def ping(host: str, tries: int = 3, seconds: float = 1.0) -> str:
    with timed(log, f"Ping {host}", server=host):
        return _ping(host, tries, seconds)


def _ping(host: str, tries: int, seconds: float) -> str:
    address = addresses(host)[0]
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP)
    except OSError as err:
        raise RemoteError("denied", "The app may not send pings from where it runs") from err
    with sock:
        for number in range(1, tries + 1):
            try:
                if _echo(sock, address, number, seconds):
                    return "Success"
            except OSError:
                continue
    raise RemoteError("timeout", "No reply to ping. A firewall may block it")


def xdping(host: str, port: int = 80, seconds: float = 5.0) -> str:
    """Ask the registration service whether it would take a request. Nothing is registered."""
    with timed(log, f"Registration port of {host}:{port}", server=host, port=port) as found:
        found["result"] = result = _xdping(host, port, seconds)
    return result


def _xdping(host: str, port: int, seconds: float) -> str:
    if not valid_host(host):
        raise RemoteError("protocol", "That is not a valid server name")
    address = addresses(host)[0]
    request = (
        "POST /Citrix/CdsController/IRegistrar HTTP/1.1\r\n"
        "Content-Type: application/soap+xml; charset=utf-8\r\n"
        f"Host: {host}:{port}\r\n"
        "Content-Length: 1\r\nExpect: 100-continue\r\nConnection: Close\r\n\r\n"
    )
    try:
        with socket.create_connection((address, port), timeout=seconds) as sock:
            sock.sendall(request.encode("ascii"))
            answer = b""
            deadline = time.monotonic() + seconds
            while b"\n" not in answer and len(answer) < 4096:
                sock.settimeout(max(0.01, deadline - time.monotonic()))
                part = sock.recv(1024)
                if not part:
                    break
                answer += part
    except ConnectionRefusedError:
        return "Connection refused"
    except ConnectionResetError:
        return "Connection closed"
    except OSError:
        return "No answer"
    return answer.split(b"\n", 1)[0].decode("ascii", "replace").strip()[:100] or "Connection closed"


# Reporting -------------------------------------------------------------------
def report(ctx: Context, check: str, entity: str, reading: Reading | None) -> None:
    """Report one {value} or {error} reading."""
    if reading is None:
        ctx.failed(check, entity, NO_VALUE)
    elif "error" in reading:
        ctx.failed(check, entity, reading["error"])
    else:
        ctx.observe(check, entity, reading.get("value"))


def _local(ctx: Context, server: str, mapping: Mapping[str, str]) -> None:
    readers = {"ipv4": addresses, "ping": ping, "xdping": xdping}
    for fact in LOCAL_FACTS:
        if fact not in mapping:
            continue
        try:
            ctx.observe(mapping[fact], server, readers[fact](server))
        except RemoteError as err:
            ctx.failed(mapping[fact], server, err)


def _report_disks(ctx: Context, check: str, server: str, rows: list[Reading]) -> None:
    disks = [row for row in rows if row.get("row") == "disk"]
    for disk in disks:
        report(ctx, check, f"{server}|{disk['drive']}", disk)
    if not disks:
        failure = next((row for row in rows if row.get("key") == "disks"), None)
        report(ctx, check, server, failure)


def _crowdstrike(fact: str, found: Mapping[str, Reading]) -> Reading | None:
    """The reading for one sensor fact, or None when the sensor is not installed."""
    service = found.get("crowdstrike_service", {"error": NO_VALUE})
    driver = found.get("crowdstrike_driver", {"error": NO_VALUE})
    states = (service.get("value"), driver.get("value"))
    if states == ("Not installed", "Not installed"):
        return None
    if fact == "crowdstrike_version":
        return found.get(fact, {"error": NO_VALUE})
    registry = found.get("crowdstrike_registry", {"error": NO_VALUE})
    if fact in REGISTRY_FACTS:
        if "error" in registry:
            return registry
        return {"value": (registry.get("value") or {}).get(REGISTRY_FACTS[fact])}
    for reading in (service, driver, registry):
        if "error" in reading:
            return reading
    agent = bool((registry.get("value") or {}).get("agent_id"))
    return {"value": {"service": states[0], "driver": states[1], "agent_id": agent}}


def _remote(ctx: Context, server: str, services: tuple[str, ...], mapping: Mapping[str, str]) -> None:
    facts = [fact for fact in mapping if fact not in LOCAL_FACTS]
    if not facts:
        return
    checks = [mapping[fact] for fact in facts]
    if ctx.windows is None:
        ctx.na(checks, server, NO_ACCOUNT)
        return
    params = {
        "groups": sorted({_group(fact) for fact in facts}),
        "patterns": list(services),
        "services": [fact.split(":", 1)[1] for fact in facts if fact.startswith("service:")],
        "event_hours": EVENT_HOURS,
    }
    try:
        rows = ctx.ps.run(server, "server_facts", params, timeout=SCRIPT_SECONDS)
    except RemoteError as err:
        ctx.failed(checks, server, err)
        return
    found = {row["key"]: row for row in rows if "key" in row}
    for fact in facts:
        if fact == "disks":
            _report_disks(ctx, mapping[fact], server, rows)
        elif fact.startswith("crowdstrike"):
            reading = _crowdstrike(fact, found)
            if reading is None:
                ctx.na(mapping[fact], server, "CrowdStrike is not installed on this server")
            else:
                report(ctx, mapping[fact], server, reading)
        else:
            report(ctx, mapping[fact], server, found.get(fact))


def _group(fact: str) -> str:
    return "services" if fact.startswith("service:") else GROUP_OF[fact]


def unique(names: Iterable[str]) -> list[str]:
    """The names once each, whatever their letter case."""
    return list({name.casefold(): name for name in reversed(list(names))}.values())[::-1]


def collect_server_facts(
    ctx: Context, servers: Iterable[str], services: Iterable[str], mapping: Mapping[str, str]
) -> None:
    """Read the mapped facts from every server, several at a time. See the top of this file."""
    unknown = [f for f in mapping if f not in LOCAL_FACTS and f not in GROUP_OF and f[:8] != "service:"]
    if unknown:
        raise ValueError(f"Unknown server facts: {', '.join(unknown)}")
    patterns = tuple(services)

    def one(server: str) -> None:
        ctx.progress(f"Reading {server}")
        _local(ctx, server, mapping)
        ctx.check_cancelled()
        _remote(ctx, server, patterns, mapping)

    ctx.map(one, unique(servers))
