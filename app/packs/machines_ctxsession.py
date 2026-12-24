"""Reads the text of Citrix `ctxsession.exe /v` on a machine."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.context import Context
from app.models import RemoteError

SCRIPT = "machines_ctxsession"
HEADER = re.compile(r"^\s*Session\s*Id\s*:?\s*(\d+)\s*:?\s*$", re.IGNORECASE)
EDT_SECTION = re.compile(r"^\s*EDT\s+(.+?)\s+Statistics\s*:\s*$", re.IGNORECASE)
ANY_SECTION = re.compile(r"^\s*[^:=]+:\s*$")
EDT_LINE = re.compile(
    r"Bandwidth\s+(?P<bandwidth>[^,]+),\s*RTT\s+(?P<rtt>[^,]+)(?:,\s*EDT\s+MTU:\s*(?P<mtu>\d+))?",
    re.IGNORECASE,
)
SUFFIX = re.compile(r"\s*\([^)]*\)\s*$")


@dataclass
class SessionText:
    session_id: int
    fields: dict[str, str] = field(default_factory=dict)  # names in lower case, without "(...)" at the end
    statistics: dict[str, str] = field(default_factory=dict)
    edt: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def transport(self) -> str:
        """UDP, TCP, or "" when the line is missing or new."""
        found = re.match(r"\s*(UDP|TCP)", self.fields.get("transport protocols", ""), re.IGNORECASE)
        return found.group(1).upper() if found else ""


def _read_line(session: SessionText, channel: str, line: str) -> None:
    if edt := EDT_LINE.search(line):
        mtu = edt["mtu"]
        session.edt[channel or "All"] = {
            "bandwidth": edt["bandwidth"].strip(),
            "rtt": edt["rtt"].strip(),
            "mtu": int(mtu) if mtu else None,
        }
    elif " = " in line:
        name, value = line.split(" = ", 1)
        session.statistics[name.strip()] = value.strip()
    elif ":" in line:
        name, value = line.split(":", 1)
        session.fields[SUFFIX.sub("", name.strip()).casefold()] = value.strip()


def parse(text: str) -> list[SessionText]:
    """Raises ValueError when there is text but no session in it."""
    sessions: list[SessionText] = []
    channel = ""
    for line in text.splitlines():
        if header := HEADER.match(line):
            sessions.append(SessionText(int(header.group(1))))
            channel = ""
        elif not sessions:
            continue
        elif section := EDT_SECTION.match(line):
            channel = section.group(1)
        elif ANY_SECTION.match(line) and "statistics" in line.casefold():
            channel = ""
        else:
            _read_line(sessions[-1], channel, line)
    if text.strip() and not sessions:
        raise ValueError("ctxsession answered in a form this app does not know")
    return sessions


def _read(ctx: Context, host: str) -> list[SessionText]:
    rows = ctx.ps.run(host, SCRIPT, {})
    row = next((r for r in rows if r.get("key") == "ctxsession"), None)
    if row is None or row.get("error") or not isinstance(row.get("value"), dict):
        raise RemoteError("script", (row or {}).get("error") or "ctxsession gave no answer")
    try:
        return parse(str(row["value"].get("text") or ""))
    except ValueError as err:
        raise RemoteError("script", str(err)) from err


def read_host(ctx: Context, host: str) -> list[SessionText]:
    """The sessions on one machine, read once in each run."""
    return ctx.cached(f"machines:ctxsession:{host.casefold()}", lambda: _read(ctx, host))


def find(sessions: list[SessionText], session_id: Any, only_one_expected: bool) -> SessionText:
    """Newer Citrix versions report session ID -1. Then the match is sure only for a single session."""
    if isinstance(session_id, int) and session_id >= 0:
        for session in sessions:
            if session.session_id == session_id:
                return session
        raise RemoteError("script", f"ctxsession did not list session {session_id}")
    if only_one_expected and len(sessions) == 1:
        return sessions[0]
    raise RemoteError("script", "Citrix gave no session number, so this session could not be matched")
