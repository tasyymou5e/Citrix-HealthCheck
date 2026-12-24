"""Reads profile folders on a file share and says what is there. No rules here.

One folder is read at a time. Only folder listings are used: no file is opened. Links to other folders are counted,
never followed. A folder that cannot be read makes the profile incomplete; it is never counted as empty.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from app.connect.smb import Entry
from app.models import RemoteError

FSLOGIX, OFFICE, CPM, UNKNOWN = "FSLogix", "FSLogix ODFC", "CPM", "Unknown"
MAX_DEPTH = 64
MAX_FOLDERS = 250_000  # in one profile
BREAKDOWN_DEPTH = 8
SYSTEM_FOLDERS = {
    "$recycle.bin",
    "system volume information",
    "dfsrprivate",
    ".snapshot",
    "~snapshot",
    "lost+found",
    "_archived-profiles",  # where the clean-up puts profiles of people who left
}

LINKED = "This folder is a link and was not followed. If it holds profile folders, enter it as its own profile share"

EDGE = r"AppData\Local\Microsoft\Edge\User Data"
CHROME = r"AppData\Local\Google\Chrome\User Data"
TEAMS = (
    r"AppData\Roaming\Microsoft\Teams",
    r"AppData\Local\Microsoft\Teams",
    r"AppData\Local\Packages\MSTeams_8wekyb3d8bbwe\LocalCache",
)
KNOWN_FOLDERS = (
    EDGE,
    CHROME,
    *TEAMS,
    r"AppData\Local\Microsoft\Outlook",
    r"AppData\Local\Temp",
    r"AppData\Local\CrashDumps",
    r"AppData\Local\Epic\Hyperdrive\Cache",
)
BROWSER_CACHES = {
    "cache",
    "code cache",
    "gpucache",
    "service worker",
    "media cache",
    "shadercache",
    "grshadercache",
    "dawncache",
    "dawngraphitecache",
    "dawnwebgpucache",
}
_KNOWN = {"\\" + name.casefold(): name for name in KNOWN_FOLDERS}
_LAST_PARTS = {name.rsplit("\\", 1)[-1] for name in _KNOWN}
_SID_FIRST = re.compile(r"^S-1-\d+(?:-\d+)+_(.+)$", re.IGNORECASE)
_SID_LAST = re.compile(r"^(.+)_S-1-\d+(?:-\d+)+$", re.IGNORECASE)
_DISK = re.compile(r"\.vhdx?$", re.IGNORECASE)
_DISK_PREFIX = re.compile(r"^(?:Profile|ODFC)_", re.IGNORECASE)


class Share(Protocol):
    def scan(self, path: str, root: bool = False) -> Iterator[Entry]: ...


class ShareLost(RemoteError):
    """The file server is gone or refuses the account, so no further folder can be read."""


@dataclass
class Profile:
    """One FSLogix container file, or one whole Citrix profile folder."""

    root: str
    folder: str  # below root; for a container this includes the file name
    user: str
    engine: str
    size: int | None = 0
    files: int | None = 0
    last_write: datetime | None = None
    complete: bool = True  # False: `size` is only what could be read
    folder_complete: bool = True  # False: something beside the container could not be read
    containers: int = 0  # Citrix container files, counted in `size`
    container_bytes: int = 0
    known: dict[str, int] = field(default_factory=dict)  # known folder -> bytes, Citrix profiles only
    cache: int = 0  # browser and Teams caches in bytes
    links: int = 0

    @property
    def largest(self) -> tuple[str, int] | None:
        return max(self.known.items(), key=lambda item: item[1]) if self.known else None


@dataclass
class TopFolder:
    profiles: list[Profile]
    read: int = 0  # folders
    unreadable: list[tuple[str, str]] = field(default_factory=list)  # full path, reason


@dataclass
class _Disk:
    path: str
    size: int
    modified: datetime | None


@dataclass
class _Walk:
    size: int = 0
    files: int = 0
    last_write: datetime | None = None
    disks: list[_Disk] = field(default_factory=list)
    citrix: bool = False
    known: dict[str, int] = field(default_factory=dict)
    cache: int = 0
    links: int = 0
    read: int = 0
    unreadable: list[tuple[str, str]] = field(default_factory=list)


def resolve_profile_user(folder: str, engine: str, known_domains: Iterable[str] = ()) -> str:
    """The user name in a profile folder name. A dot is kept unless a known domain follows it."""
    name = folder.rsplit("\\", 1)[-1]
    found = _SID_FIRST.match(name) or _SID_LAST.match(name)
    if found:
        return found[1]
    if engine != CPM:
        return name
    for domain in sorted(known_domains, key=len, reverse=True):
        ending = "." + domain
        if len(name) > len(ending) and name.casefold().endswith(ending.casefold()):
            return name[: -len(ending)]
    return name


def container_user(path: str) -> str:
    """The user of an FSLogix container: from the SID folder, else from the file name, else the folder."""
    parent, _, name = path.rpartition("\\")
    folder = parent.rsplit("\\", 1)[-1]
    if folder and (_SID_FIRST.match(folder) or _SID_LAST.match(folder)):
        return resolve_profile_user(folder, FSLOGIX)
    stem = _DISK.sub("", name)
    if _DISK_PREFIX.match(stem) or not folder:
        return resolve_profile_user(_DISK_PREFIX.sub("", stem) or stem, FSLOGIX)
    return folder


def is_citrix(path: str) -> bool:
    """True when a folder or container file sits where only Citrix Profile Management puts it."""
    parts = path.casefold().split("\\")
    folders = parts[:-1] if _DISK.search(path) else parts
    if any(p.startswith("upm_profile") or p in ("profilecontainer", "mirrorfolders") for p in folders):
        return True
    return bool(_DISK.search(path)) and folders[-1:] == ["onedrive"] and parts[-1].startswith("onedrive.")


def _later(one: datetime | None, two: datetime | None) -> datetime | None:
    return max((t for t in (one, two) if t), default=None)


class Scanner:
    """Reads one share. `tick` is called before each folder and may raise to stop the scan.

    `shares` are the paths that are scanned on their own, so a link at one of them is not missed here."""

    def __init__(
        self,
        share: Share,
        root: str,
        engine: str = "auto",
        known_domains: Iterable[str] = (),
        tick: Callable[[], None] = lambda: None,
        shares: Iterable[str] = (),
    ) -> None:
        self._share = share
        self._root = root
        self._engine = engine
        self._domains = [d for d in known_domains if d]
        self._tick = tick
        self._shares = {path.casefold() for path in shares}

    def _list(self, path: str, root: bool = False) -> tuple[list[Entry], RemoteError | None]:
        """What could be listed, and why the rest could not. A lost connection is tried once more."""
        for attempt in (1, 2):
            self._tick()
            found: list[Entry] = []
            try:
                for entry in self._share.scan(path, root):
                    found.append(entry)
            except RemoteError as err:
                if err.kind == "auth" or (err.kind == "unreachable" and attempt == 2):
                    self._tick()
                    raise ShareLost(err.kind, str(err)) from err  # type: ignore[arg-type]
                if err.kind == "unreachable":
                    continue
                return found, err
            return found, None
        raise AssertionError("unreachable")

    def folders(self) -> Iterator[TopFolder]:
        """One result for each folder or container file in the root. Raises RemoteError for an unreadable root."""
        entries, problem = self._list(self._root, root=True)
        if problem and not entries:
            raise problem
        yield from self._each(entries, "")
        if problem:
            yield TopFolder([], 0, [(self._root, str(problem))])

    def _each(self, entries: list[Entry], prefix: str) -> Iterator[TopFolder]:
        domains = {d.casefold() for d in self._domains}
        for entry in sorted(entries, key=lambda e: e.name.casefold()):
            name = prefix + entry.name
            if not entry.is_dir:
                if _DISK.search(entry.name):
                    yield TopFolder([self._container(_Disk(name, entry.size, entry.modified), True)])
            elif entry.name.casefold() in SYSTEM_FOLDERS:
                continue
            elif entry.is_link:
                if self._path(name).casefold() not in self._shares:
                    yield TopFolder([], 0, [(self._path(name), LINKED)])
            elif not prefix and entry.name.casefold() in domains:
                inside, problem = self._list(self._path(name))
                yield from self._each(inside, name + "\\")
                gone = [(self._path(name), str(problem))] if problem else []
                yield TopFolder([], 0 if problem else 1, gone)
            else:
                yield self._top(name)

    def _path(self, name: str) -> str:
        return f"{self._root}\\{name}" if name else self._root

    def _container(self, disk: _Disk, folder_complete: bool) -> Profile:
        name = disk.path.rsplit("\\", 1)[-1].casefold()
        engine = OFFICE if name.startswith("odfc") else FSLOGIX
        if self._engine == CPM and not _DISK_PREFIX.match(name):
            engine = CPM
        return Profile(
            self._root,
            disk.path,
            container_user(disk.path),
            engine,
            disk.size,
            1,
            disk.modified,
            folder_complete=folder_complete,
            containers=int(engine == CPM),
            container_bytes=disk.size if engine == CPM else 0,
        )

    def _top(self, name: str) -> TopFolder:
        walk = self._walk(name)
        whole = not walk.unreadable
        single = walk.citrix or self._engine == CPM and not self._fslogix_disks(walk)
        if walk.disks and not single:
            profiles = [self._container(disk, whole) for disk in walk.disks]
            return TopFolder(profiles, walk.read, walk.unreadable)
        engine = CPM if single else UNKNOWN
        readable = walk.read > 0 or walk.files > 0
        profile = Profile(
            self._root,
            name,
            resolve_profile_user(name, CPM, self._domains),
            engine,
            walk.size if readable else None,
            walk.files if readable else None,
            walk.last_write,
            complete=whole,
            folder_complete=whole,
            containers=len(walk.disks),
            container_bytes=sum(d.size for d in walk.disks),
            known=walk.known,
            cache=walk.cache,
            links=walk.links,
        )
        return TopFolder([profile], walk.read, walk.unreadable)

    @staticmethod
    def _fslogix_disks(walk: _Walk) -> bool:
        return any(_DISK_PREFIX.match(d.path.rsplit("\\", 1)[-1]) for d in walk.disks)

    def _walk(
        self,
        top: str,
        add: Callable[[str, int], None] | None = None,
        stop: Callable[[], bool] = lambda: False,
    ) -> _Walk:
        """Adds up one folder tree. `add` is told each folder's own bytes; `stop` ends it early."""
        walk = _Walk()
        waiting: list[tuple[str, int, str | None, bool]] = [(top, 1, *_kind(top, None, False))]
        while waiting:
            path, depth, known, cache = waiting.pop()
            if stop():
                walk.unreadable.append((self._path(path), "Not read: the time was up"))
                break
            if depth > MAX_DEPTH or walk.read >= MAX_FOLDERS:
                why = "too deep" if depth > MAX_DEPTH else "the profile has too many folders"
                walk.unreadable.append((self._path(path), f"Not read: {why}"))
                if walk.read >= MAX_FOLDERS:
                    break
                continue
            walk.citrix = walk.citrix or is_citrix(path)
            entries, problem = self._list(self._path(path))
            if problem:
                walk.unreadable.append((self._path(path), str(problem)))
            else:
                walk.read += 1
            here = 0
            for entry in entries:
                inside = f"{path}\\{entry.name}"
                if entry.is_link:
                    walk.links += 1
                elif entry.is_dir:
                    waiting.append((inside, depth + 1, *_kind(inside, known, cache)))
                else:
                    here += entry.size
                    walk.files += 1
                    walk.last_write = _later(walk.last_write, entry.modified)
                    if _DISK.search(entry.name):
                        walk.disks.append(_Disk(inside, entry.size, entry.modified))
                        walk.citrix = walk.citrix or is_citrix(inside)
            walk.size += here
            if known:
                walk.known[known] = walk.known.get(known, 0) + here
            walk.cache += here if cache else 0
            if add:
                add(path, here)
        return walk

    def breakdown(
        self, folder: str, top: int = 25, stop: Callable[[], bool] = lambda: False
    ) -> dict[str, Any]:
        """The largest folders inside one profile. A folder's size includes everything below it."""
        totals: dict[str, int] = {}
        depth = folder.count("\\") + 1

        def add(path: str, size: int) -> None:
            parts = path.split("\\")
            for end in range(depth + 1, min(len(parts), depth + BREAKDOWN_DEPTH) + 1):
                name = "\\".join(parts[depth:end])
                totals[name] = totals.get(name, 0) + size

        walk = self._walk(folder, add, stop)
        if not walk.read and not walk.files:
            raise RemoteError("denied", walk.unreadable[0][1])
        return {
            "folders": _largest(totals, top),
            "size_bytes": walk.size,
            "file_count": walk.files,
            "complete": not walk.unreadable,
            "unreadable": [{"path": p, "reason": r} for p, r in walk.unreadable[:50]],
            "unreadable_count": len(walk.unreadable),
        }


def _kind(path: str, known: str | None, cache: bool) -> tuple[str | None, bool]:
    """Which known folder this path is in, and whether it is a browser or Teams cache."""
    lower = "\\" + path.casefold()
    name = lower.rsplit("\\", 1)[-1]
    if known is None and name in _LAST_PARTS:
        known = next((full for end, full in _KNOWN.items() if lower.endswith(end)), None)
    if known in TEAMS or (known in (EDGE, CHROME) and name in BROWSER_CACHES):
        cache = True
    return known, cache


def _largest(totals: dict[str, int], top: int) -> list[dict[str, Any]]:
    """Leaves out a folder when nearly all of it is one folder inside it, which says more."""
    explained = set()
    for name, size in totals.items():
        parent = name.rpartition("\\")[0]
        if parent and size and size >= 0.9 * totals[parent]:
            explained.add(parent)
    rows = [(name, size) for name, size in totals.items() if size and name not in explained]
    rows.sort(key=lambda row: (-row[1], row[0]))
    return [{"folder": name, "bytes": size} for name, size in rows[:top]]
