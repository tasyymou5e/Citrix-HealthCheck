"""Removes and moves files on Windows file shares. Only the profile clean-up uses it; every check uses `SmbShare`.

Removing and moving act on a link itself, never on what it points to: the library opens the path with
FILE_OPEN_REPARSE_POINT. That holds for the last part of a path only, so the caller checks the parts above it."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import smbclient
from smbprotocol.exceptions import SMBException
from smbprotocol.open import CreateOptions

from app.connect.smb import DENIED, MISSING, Entry, SmbShare, _entry, _server, _status
from app.models import RemoteError

IN_USE = {0xC0000043, 0xC0000054, 0xC0000056, 0xC0000121}
NOT_EMPTY = 0xC0000101
EXISTS = 0xC0000035


class InUse(RemoteError):
    """Another computer or the server has the file open, so it was left alone."""

    def __init__(self) -> None:
        super().__init__("denied", "The file or folder is in use")


class NotEmpty(RemoteError):
    def __init__(self) -> None:
        super().__init__("denied", "The folder is not empty")


class SmbCleaner(SmbShare):
    def look(self, folder: str, name: str, root: bool = False) -> Entry | None:
        """One entry of a folder, as the listing shows it. None when it is not there."""

        def ask() -> Entry | None:
            flags = 0 if root else CreateOptions.FILE_OPEN_REPARSE_POINT
            with smbclient.scandir(folder, search_pattern=name, create_options=flags, **self._how()) as found:
                for one in found:
                    if one.name.casefold() == name.casefold():
                        return _entry(one.name, one.smb_info)
            return None

        _server(f"{folder}\\{name}")
        try:
            return self._act(folder, ask)
        except RemoteError as err:
            if isinstance(err.__cause__, Exception) and _status(err.__cause__) in MISSING | {0xC000000F}:
                return None
            raise

    def remove_file(self, path: str) -> None:
        self._act(path, lambda: smbclient.remove(path, **self._how()), gone_is_fine=True)

    def remove_folder(self, path: str) -> None:
        """Removes an empty folder, or a link without touching its target."""
        self._act(path, lambda: smbclient.rmdir(path, **self._how()), gone_is_fine=True)

    def make_folder(self, path: str) -> None:
        self._act(path, lambda: smbclient.mkdir(path, **self._how()))

    def move(self, path: str, target: str) -> None:
        """Renames within one share. Never replaces anything."""
        _server(target)
        self._act(path, lambda: smbclient.rename(path, target, **self._how()))

    def _act(self, path: str, action: Callable[[], Any], gone_is_fine: bool = False) -> Any:
        server = _server(path)
        if self._refused:
            raise RemoteError("auth", self._refused)
        self._sign_in(server)
        try:
            return action()
        except (SMBException, OSError, ValueError) as err:
            status = _status(err)
            if gone_is_fine and status in MISSING:
                return None
            if status in IN_USE:
                raise InUse from err
            if status == NOT_EMPTY:
                raise NotEmpty from err
            if status == EXISTS:
                raise RemoteError("denied", "Something with that name is already there") from err
            if status in DENIED:
                raise RemoteError(
                    "denied", "Access denied. The account may not change this file or folder"
                ) from err
            raise self._explain(err) from err
