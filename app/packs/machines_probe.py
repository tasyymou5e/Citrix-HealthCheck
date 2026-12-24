"""Name lookup, ping and the C$ test, run from the app itself."""

from __future__ import annotations

import logging
import os
import socket
import struct
import time
from collections.abc import Iterator

from app.connect.tcp import summary
from app.context import Context
from app.logs import timed
from app.models import RemoteError

log = logging.getLogger("citrix_health.probe")
PING_TRIES = 3
PING_SECONDS = 1.0
NOT_FOUND = {socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME)}


def resolve(host: str) -> list[str]:
    """Addresses in DNS. An empty list means DNS answered that the name does not exist."""
    try:
        found = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as err:
        if isinstance(err, socket.gaierror) and err.errno in NOT_FOUND:
            return []
        raise RemoteError("unreachable", f"The name could not be looked up: {err}") from err
    ordered = sorted(found, key=lambda entry: entry[0] != socket.AF_INET)
    return list(dict.fromkeys(str(entry[4][0]) for entry in ordered))


def echo_request(number: int) -> bytes:
    body = struct.pack("!BBHHH", 8, 0, 0, 0, number) + b"citrix-health-ok"
    total = sum(struct.unpack(f"!{len(body) // 2}H", body))
    total = (total >> 16) + (total & 0xFFFF)
    total += total >> 16
    return body[:2] + struct.pack("!H", ~total & 0xFFFF) + body[4:]


def _one_ping(sock: socket.socket, address: str, number: int) -> float | None:
    started = time.monotonic()
    sock.sendto(echo_request(number), (address, 0))
    while (left := PING_SECONDS - (time.monotonic() - started)) > 0:
        sock.settimeout(left)
        try:
            reply = sock.recv(1024)
        except TimeoutError:
            return None
        if len(reply) >= 8 and reply[0] == 0 and struct.unpack("!H", reply[6:8])[0] == number:
            return round((time.monotonic() - started) * 1000, 2)
    return None


def ping(host: str) -> float:
    """Reply time in ms. No reply is a RemoteError: a firewall may drop ping, so it proves nothing."""
    with timed(log, f"Ping {host}", server=host) as found:
        for taken in _pings(host, PING_TRIES):
            if taken is not None:
                found["reply_ms"] = round(taken, 1)
                return round(taken, 1)
        raise RemoteError(
            "unreachable", "No reply to ping. The machine may be down, or a firewall may block ping"
        )


def ping_times(host: str, attempts: int, pause: float = 0.1) -> list[float | None]:
    """Reply time in ms of each ping; None when no reply came."""
    with timed(log, f"Ping {host}", server=host) as found:
        times = list(_pings(host, attempts, pause))
        found |= summary(times)
    return times


def _pings(host: str, attempts: int, pause: float = 0) -> Iterator[float | None]:
    try:
        address = socket.gethostbyname(host)
    except (OSError, UnicodeError) as err:
        raise RemoteError("unreachable", "Not pinged: the name has no IPv4 address in DNS") from err
    first = int.from_bytes(os.urandom(2)) & 0x7FFF
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP) as sock:
            for attempt in range(attempts):
                if attempt and pause:
                    time.sleep(pause)
                yield _one_ping(sock, address, first + attempt)
    except PermissionError as err:
        raise RemoteError("denied", "This app's container is not allowed to send ping") from err
    except OSError as err:
        raise RemoteError("unreachable", f"Ping could not be sent: {err}") from err


def share(ctx: Context, host: str) -> None:
    """Opens the administrative share. Raises RemoteError when it does not open."""
    from app.connect.smb import SmbShare

    if ctx.windows is None:
        raise RemoteError("denied", "No Windows account is set")
    SmbShare(ctx.windows).check(f"\\\\{host}\\C$")
