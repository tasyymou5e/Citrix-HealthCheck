"""Times TCP connections from the app's own server."""

from __future__ import annotations

import logging
import socket
import time
from typing import Any

from app.logs import timed
from app.models import RemoteError

log = logging.getLogger("citrix_health.probe")

ATTEMPTS = 10
TIMEOUT_MS = 2000
PAUSE_SECONDS = 0.1


def probe(
    host: str, port: int, attempts: int = ATTEMPTS, timeout_ms: int = TIMEOUT_MS, pause: float = PAUSE_SECONDS
) -> list[float | None]:
    """Connect time in ms for each attempt; None when it failed. The name lookup is not part of the time."""
    with timed(log, f"TCP probe of {host}:{port}", server=host, port=port) as found:
        times = _times(host, port, attempts, timeout_ms, pause)
        found |= summary(times)
    return times


def summary(times: list[float | None]) -> dict[str, Any]:
    """What the log says of a round of attempts."""
    answered = sorted(t for t in times if t is not None)
    found: dict[str, Any] = {"attempts": len(times), "failed": len(times) - len(answered)}
    if answered:
        found |= {"lowest_ms": answered[0], "middle_ms": answered[len(answered) // 2]}
    return found


def _times(host: str, port: int, attempts: int, timeout_ms: int, pause: float) -> list[float | None]:
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as err:
        raise RemoteError("unreachable", f"The name {host} could not be found") from err
    family, kind, protocol, _, address = found[0]
    times: list[float | None] = []
    for number in range(attempts):
        if number:
            time.sleep(pause)
        with socket.socket(family, kind, protocol) as sock:
            sock.settimeout(timeout_ms / 1000)
            start = time.perf_counter()
            try:
                sock.connect(address)
            except OSError:
                times.append(None)
            else:
                times.append(round((time.perf_counter() - start) * 1000, 2))
    return times
