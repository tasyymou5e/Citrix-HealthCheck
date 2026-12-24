"""Runs a shipped script on a Windows server over WinRM, as the entered account."""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import socket
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

import requests
from pypsrp.complex_objects import PSInvocationState
from pypsrp.exceptions import AuthenticationError, WinRMError, WinRMTransportError, WSManFaultError
from pypsrp.powershell import PowerShell, RunspacePool
from pypsrp.wsman import WSMan

from app.connect.one_proof import guard
from app.logs import timed
from app.models import Cancelled, RemoteError, Site, WindowsCredential

log = logging.getLogger("citrix_health.winrm")
SCRIPTS = Path(__file__).resolve().parent.parent / "remote"
HOST_PATTERN = re.compile(
    r"^(?=.{1,253}$)[A-Za-z0-9_]([A-Za-z0-9_-]{0,62})(\.[A-Za-z0-9_]([A-Za-z0-9_-]{0,62}))*$"
)
SCRIPT_PATTERN = re.compile(r"^[a-z0-9_]+$")
ACCESS_DENIED = 5
REJECTED = (
    "preauthentication failed",
    "client not found in kerberos",
    "credentials have been revoked",
    "password has expired",
    "logon failure",
)


def valid_host(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return bool(HOST_PATTERN.match(host))
    return True


class WinRm:
    def __init__(self, site: Site, credential: WindowsCredential) -> None:
        self._site = site
        self._credential = credential
        self.check: Callable[[], None] = lambda: None  # raises when a running script must stop

    def _wsman(self, host: str) -> WSMan:
        https = self._site.get("winrm_transport") == "https"
        wsman = WSMan(
            host,
            port=5986 if https else 5985,
            ssl=https,
            auth=self._site.get("winrm_auth"),
            username=self._credential.username,
            password=self._credential.password.reveal(),
            cert_validation=bool(self._site.get("verify_tls")),
            encryption="auto" if https else "always",
            connection_timeout=10,
            operation_timeout=10,
            read_timeout=30,
            no_proxy=True,
        )
        build = wsman.transport._build_session

        def build_session() -> requests.Session:
            session = build()
            guard(session.auth, self._credential)
            return session

        wsman.transport._build_session = build_session  # type: ignore[method-assign]
        return wsman

    def run(
        self, host: str, script: str, params: dict[str, Any] | None = None, timeout: int = 60
    ) -> list[dict[str, Any]]:
        if not valid_host(host):
            raise RemoteError("protocol", "That is not a valid server name")
        if not SCRIPT_PATTERN.match(script):
            raise RemoteError("protocol", "Unknown script")
        https = self._site.get("winrm_transport") == "https"
        with timed(
            log,
            f"Script {script} on {host}",
            server=host,
            script=script,
            parameters=sorted(params or {}) or None,  # the names only: a value may be private
            port=5986 if https else 5985,
            auth=self._site.get("winrm_auth"),
        ) as found:
            rows = self._run(host, script, params, timeout)
            found["rows"] = len(rows)
        return rows

    def _run(
        self, host: str, script: str, params: dict[str, Any] | None, timeout: int
    ) -> list[dict[str, Any]]:
        common = (SCRIPTS / "common.ps1").read_text("utf-8")
        body = (SCRIPTS / f"{script}.ps1").read_text("utf-8")
        text = f"param([string]$Json)\n$P = $Json | ConvertFrom-Json\n{common}\n{body}"
        try:
            with self._wsman(host) as wsman, RunspacePool(wsman) as pool:
                shell = PowerShell(pool)
                shell.add_script(text).add_parameter("Json", json.dumps(params or {}))
                shell.begin_invoke()
                deadline = time.monotonic() + timeout
                while shell.state == PSInvocationState.RUNNING:
                    if time.monotonic() > deadline:
                        shell.stop()
                        raise RemoteError("timeout", f"No answer within {timeout} seconds")
                    try:
                        self.check()
                    except Cancelled:
                        with suppress(Exception):  # the person's wish counts, whatever the server says to it
                            shell.stop()
                        raise
                    shell.poll_invoke(timeout=5)
                return _lines(shell)
        except (Cancelled, RemoteError):
            raise
        except AuthenticationError as err:
            raise RemoteError("auth", "The server refused the user name or password") from err
        except WSManFaultError as err:
            if err.code == ACCESS_DENIED:
                raise RemoteError(
                    "denied", "The account signed in but may not use remote management there"
                ) from err
            raise RemoteError("protocol", f"Remote management error {err.code}") from err
        except WinRMTransportError as err:
            raise RemoteError("protocol", f"Remote management answered with HTTP {err.code}") from err
        except requests.exceptions.SSLError as err:
            raise RemoteError("unreachable", "The server's TLS certificate is not trusted") from err
        except requests.exceptions.Timeout as err:
            raise RemoteError("timeout", "The server did not answer in time") from err
        except (requests.exceptions.ConnectionError, socket.gaierror, OSError) as err:
            raise RemoteError("unreachable", _unreachable(host)) from err
        except WinRMError as err:
            raise RemoteError("protocol", f"Remote management failed ({type(err).__name__})") from err
        except Exception as err:  # noqa: BLE001 - sign-in libraries raise many types; their text may hold details
            name = type(err).__name__
            if "Spnego" in name or "GSS" in name or "Credential" in name or "Logon" in name:
                raise _sign_in_fault(err) from err
            raise RemoteError("protocol", f"Unexpected remote management error ({name})") from err


def _sign_in_fault(err: Exception) -> RemoteError:
    """Only a rejected user name or password is `auth`: that kind counts towards the refusal limit."""
    text = str(err).casefold()
    if type(err).__name__ == "InvalidCredentialError" or any(p in text for p in REJECTED):
        return RemoteError("auth", "The server refused the user name or password")
    if "clock skew" in text:
        return RemoteError(
            "protocol", "Kerberos sign-in failed: this computer's clock differs from the domain's"
        )
    if "cannot find kdc" in text or "cannot contact any kdc" in text:
        return RemoteError("protocol", "Kerberos sign-in failed: no domain controller was found. Try NTLM")
    return RemoteError("protocol", f"Sign-in could not be completed ({type(err).__name__})")


def _unreachable(host: str) -> str:
    try:
        socket.getaddrinfo(host, None)
    except OSError:
        return "The server name could not be found"
    return "The server did not accept a remote management connection"


def _lines(shell: PowerShell) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in shell.output:
        try:
            row = json.loads(str(item))
        except ValueError:
            continue  # stray output, for example a profile message
        if isinstance(row, dict):
            rows.append(row)
    for row in rows:
        if "fatal" in row:
            raise RemoteError(row.get("kind", "script"), str(row["fatal"])[:300])
    if shell.had_errors and not rows:
        first = str(shell.streams.error[0]) if shell.streams.error else "no detail"
        raise RemoteError("script", f"The script failed: {first[:300]}")
    return rows
