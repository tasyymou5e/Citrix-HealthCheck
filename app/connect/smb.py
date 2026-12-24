"""Lists folders on Windows file shares. It never opens a file and never writes (`smb_clean` does).

Only two requests are sent to a share: open a folder for listing, and list it. Names, sizes and times come from
the folder listing itself. A folder that is a link (junction, symbolic link) is opened as the link, not followed.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import smbclient
from smbprotocol.exceptions import (
    SMBAuthenticationError,
    SMBConnectionClosed,
    SMBException,
)
from smbprotocol.file_info import FileAttributes
from smbprotocol.open import CreateOptions

from app.connect import one_proof
from app.connect.one_proof import sign_in_method
from app.connect.winrm import valid_host
from app.logs import timed
from app.models import RemoteError, WindowsCredential, network_fault

log = logging.getLogger("citrix_health.smb")
CONNECT_SECONDS = 15
CHECK_SECONDS = 45
DEVICE_SHARES = ("ipc$", "print$")

# Windows status codes. The library names only some of them.
REFUSED: dict[int, str] = {
    0xC0000064: "The file server refused the user name or password",
    0xC000006A: "The file server refused the user name or password",
    0xC000006D: "The file server refused the user name or password",
    0xC000006E: "The account is restricted and may not sign in to the file server",
    0xC000006F: "The account may not sign in at this time of day",
    0xC0000070: "The account may not sign in from this computer",
    0xC0000071: "The password has expired. Change it, then try again",
    0xC0000072: "The account is disabled",
    0xC000015B: "The account does not have the right to sign in to the file server over the network",
    0xC0000193: "The account has expired",
    0xC0000224: "The password must be changed before the account can be used",
    0xC0000234: "The account is locked out",
}
# The name and password may be right, but Windows does not let the account in.
ACCOUNT_STATES = {
    text for text in REFUSED.values() if not text.endswith("refused the user name or password")
} | {text for text in one_proof.REFUSED.values() if text != one_proof.WRONG}
NO_DOMAIN = {0xC000005E, 0xC000018A, 0xC000018B, 0xC000018C, 0xC000018D}
DENIED = {0xC0000022, 0xC0000061, 0xC00000CA}
MISSING = {0xC0000034, 0xC000003A, 0xC00000CC, 0xC0000103, 0xC0000225, 0xC0000257}
NOT_FOUND = "The share or folder was not found"
NO_DOMAIN_ANSWER = "The file server could not reach a domain controller to check the account"
GONE = {0xC00000B5, 0xC000020C, 0xC000020D, 0xC0000203, 0xC000035C, 0xC00000C9}


@dataclass(frozen=True)
class Entry:
    name: str
    is_dir: bool
    is_link: bool  # a folder that points somewhere else, and is not followed
    size: int
    modified: datetime | None


class SmbShare:
    """One account's connections to file servers. After one refusal the account is not sent again."""

    def __init__(self, credential: WindowsCredential) -> None:
        self._credential = credential
        self._connections: dict[str, Any] = {}
        self._refused: str | None = None
        self._late: threading.Event | None = None

    def check(self, path: str) -> None:
        """Signs in and lists the start of the folder. The connection is closed afterwards."""
        late = self._late = threading.Event()

        def stop() -> None:
            late.set()
            self.close()

        timer = threading.Timer(CHECK_SECONDS, stop)
        timer.daemon = True
        timer.start()
        try:
            for _entry in self.scan(path, root=True):
                break
        except RemoteError as err:
            if late.is_set() and err.kind != "auth":
                raise RemoteError("timeout", "The file server did not answer in time") from err
            raise
        finally:
            timer.cancel()
            self.close()
            self._late = None

    def scan(self, path: str, root: bool = False) -> Iterator[Entry]:
        """The entries of one folder, as the server sends them. A failure part way raises RemoteError.

        `root` is the folder a person entered: it may be a DFS link or a mounted folder, so it is followed.
        """
        server = _server(path)
        if self._refused:
            raise RemoteError("auth", self._refused)
        self._sign_in(server)
        flags = 0 if root else CreateOptions.FILE_OPEN_REPARSE_POINT
        try:
            with smbclient.scandir(path, create_options=flags, **self._how()) as found:
                for one in found:
                    yield _entry(one.name, one.smb_info)
        except (SMBException, OSError, ValueError) as err:
            raise self._explain(err) from err

    def close(self) -> None:
        """Ends every connection at once, also from another thread while a read is waiting."""
        for key in list(self._connections):
            connection = self._connections.pop(key, None)
            try:
                if connection is not None:
                    connection.disconnect(close=False)
            except (SMBException, OSError) as err:
                log.info("Closing a file server connection failed: %s", type(err).__name__)

    def _how(self) -> dict[str, Any]:
        return {
            "username": self._credential.username,
            "password": self._credential.password.reveal(),
            "connection_cache": self._connections,
            "connection_timeout": CONNECT_SECONDS,
            "require_signing": True,
        }

    def _sign_in(self, server: str) -> None:
        if self._signed_in(server):
            self._register(server, {})
            return
        account = self._credential.username
        with timed(
            log, f"Sign-in to file server {server}", server=server, port=445, account=account
        ) as found:
            self._register(server, found)

    def _register(self, server: str, found: dict[str, Any]) -> None:
        method = "negotiate"
        if not self._signed_in(server):
            try:
                method = sign_in_method(self._credential, server, "cifs")
            except RemoteError as err:
                self._refused = str(err)
                raise
        found["auth"] = method
        if self._late and self._late.is_set():
            # The time ran out before there was a connection to close.
            raise RemoteError("timeout", "The file server did not answer in time")
        try:
            smbclient.register_session(server, auth_protocol=method, **self._how())
        except (SMBException, OSError, ValueError) as err:
            if _status(err) in DENIED:
                # Not proof that the password is right, so it is not reported as "denied".
                raise RemoteError("protocol", "The file server does not allow this sign-in") from err
            raise self._explain(err) from err

    def _signed_in(self, server: str) -> bool:
        connection = self._connections.get(f"{server.lower()}:445")
        return bool(connection and connection.transport.connected and connection.session_table)

    def _explain(self, err: Exception) -> RemoteError:
        found = explain(err)
        if found.kind == "auth":
            self._refused = str(found)
        return found


def _status(err: Exception) -> int | None:
    return getattr(err, "status", None) or getattr(err, "ntstatus", None)


def explain(err: Exception) -> RemoteError:
    """The library's messages may hold names and packet contents, so none is passed on."""
    status = _status(err)
    if status in REFUSED:
        return RemoteError("auth", REFUSED[status])
    if status in NO_DOMAIN:
        return RemoteError("unreachable", NO_DOMAIN_ANSWER)
    if status in DENIED:
        return RemoteError("denied", "Access denied. The account may not read this folder")
    if status in MISSING:
        # Kind "denied" because the server answers this only after it accepted the password.
        return RemoteError("denied", NOT_FOUND)
    if status in GONE or isinstance(err, SMBConnectionClosed):
        return RemoteError("unreachable", "The connection to the file server was lost")
    if type(err) is SMBException and str(err).startswith("Connection timeout"):
        # Only the first exchange has this limit, before the account is sent.
        return RemoteError("unreachable", "The file server did not answer")
    if isinstance(err, UnicodeError):
        return RemoteError("protocol", "The folder holds a name that cannot be read")
    if isinstance(err, SMBAuthenticationError):
        return RemoteError("protocol", "The file server and this app could not agree on a sign-in method")
    if status == 0xC0000033:
        return RemoteError("protocol", "The folder holds a name that cannot be read")
    if status is not None:
        return RemoteError("protocol", f"The file server answered with error 0x{int(status):08X}")
    if network_fault(err) == "name":
        return RemoteError("unreachable", "The server name could not be found")
    if isinstance(err, (OSError, ValueError)):
        return RemoteError("unreachable", "The file server could not be reached on port 445")
    return RemoteError(
        "protocol", "The file server's answer was not safe to use. SMB 2 or later with signing is needed"
    )


def _server(path: str) -> str:
    parts = path[2:].split("\\") if path.startswith("\\\\") else []
    wrong = any(p.strip() in ("", ".", "..") or set(p) & set('/:*?"<>|\0') for p in parts)
    if len(parts) < 2 or wrong or not valid_host(parts[0]) or parts[1].casefold() in DEVICE_SHARES:
        raise RemoteError("protocol", "That is not a share path such as \\\\server\\share")
    return parts[0]


def _entry(name: str, info: Any) -> Entry:
    folder = bool(info.file_attributes & FileAttributes.FILE_ATTRIBUTE_DIRECTORY)
    link = folder and bool(info.file_attributes & FileAttributes.FILE_ATTRIBUTE_REPARSE_POINT)
    return Entry(name, folder, link, 0 if folder else int(info.end_of_file), _when(info.last_write_time))


def _when(value: datetime) -> datetime | None:
    """None when the server gave no usable time (0 is the year 1601)."""
    at = value.replace(tzinfo=UTC) if value.tzinfo is None else value
    return at if 1980 <= at.year < 9999 else None
