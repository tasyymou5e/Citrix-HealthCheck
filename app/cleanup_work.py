"""The three profile clean-ups: caches, orphaned profiles, and FSLogix containers.

Each has two steps. `preview` only reads and says for every item whether it may be cleaned, and why not. `clean`
handles one item a person chose, and looks at everything again first, because hours may have passed.
What cannot be read is never treated as safe to clean."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol

from app.connect.smb import Entry
from app.connect.smb_clean import InUse, NotEmpty
from app.models import RemoteError, SignInRefused, Site
from app.packs.profiles_scan import CPM, FSLOGIX, MAX_DEPTH, SYSTEM_FOLDERS, container_user

GB = 1024**3
ARCHIVE = "_Archived-profiles"
SESSION_SECONDS = 15
COMPACT_SECONDS = 3000  # then the file server itself stops the disk tool and detaches the container
ANSWER_SECONDS = COMPACT_SECONDS + 600
DETACH_WAITS = (0, 15, 60)
LIST_SECONDS = 1800
ACCOUNT_BATCH = 200

BROWSER = ("Cache", "Code Cache", "GPUCache")
CHROME = r"AppData\Local\Google\Chrome\User Data\Default"
EDGE = r"AppData\Local\Microsoft\Edge\User Data\Default"
NEW_TEAMS = r"AppData\Local\Packages\MSTeams_8wekyb3d8bbwe\LocalCache\Microsoft\MSTeams"
# Only the contents of these folders are ever emptied, and nothing beside them.
CACHES: dict[str, tuple[str, tuple[str, ...]]] = {
    "temp": ("Temporary files", (r"AppData\Local\Temp",)),
    "crash": ("Crash dumps", (r"AppData\Local\CrashDumps",)),
    "graphics": ("Graphics cache", (r"AppData\Local\D3DSCache",)),
    "chrome": ("Chrome cache", tuple(rf"{CHROME}\{name}" for name in BROWSER)),
    "edge": ("Edge cache", tuple(rf"{EDGE}\{name}" for name in BROWSER)),
    "teams": (
        "Teams cache and logs",
        (
            r"AppData\Local\Microsoft\Teams\Cache",
            r"AppData\Local\Microsoft\Teams\GPUCache",
            rf"{NEW_TEAMS}\Logs",
        ),
    ),
}

State = Literal["ready", "kept", "unknown"]
Outcome = Literal["done", "partly", "skipped", "failed"]
_SID = re.compile(r"S-1-\d+(?:-\d+)+", re.IGNORECASE)
_VERSION = re.compile(r"[._]v\d{1,2}$", re.IGNORECASE)
# A folder per Windows version below the person's own, as Citrix makes with !CTX_OSNAME! and !CTX_PROFILEVER!.
_WINDOWS = re.compile(
    r"(win(dows)?[ ._-]?(xp|vista|\d[\d.]*)(r2)?[ ._-]?)?(x64|x86)?([._]?v\d{1,2})?", re.IGNORECASE
)


class Cleaner(Protocol):
    """What is needed of a share. `app.connect.smb_clean.SmbCleaner` is the real one."""

    def scan(self, path: str, root: bool = False) -> Iterator[Entry]: ...
    def look(self, folder: str, name: str, root: bool = False) -> Entry | None: ...
    def remove_file(self, path: str) -> None: ...
    def remove_folder(self, path: str) -> None: ...
    def make_folder(self, path: str) -> None: ...
    def move(self, path: str, target: str) -> None: ...


class Shell(Protocol):
    def run(
        self, host: str, script: str, params: dict[str, Any] | None = None, timeout: int = 60
    ) -> list[dict[str, Any]]: ...


@dataclass
class Item:
    path: str  # below the share
    user: str
    state: State
    reason: str
    bytes: int | None = None
    files: int | None = None
    last_write: datetime | None = None


@dataclass
class Result:
    outcome: Outcome
    text: str
    freed: int = 0


@dataclass
class Job:
    site: Site
    root: str
    engine: str
    settings: dict[str, Any]
    share: Cleaner
    shell: Shell
    tick: Callable[[], None] = lambda: None  # raises when the person cancels
    progress: Callable[[str], None] = lambda text: None
    nobody_signed_in: bool = False  # a person said so, because the app cannot know
    elsewhere: str = ""  # another saved site that uses the same share, whose sessions are not asked for
    notes: list[str] = field(default_factory=list)  # what the person should know about the preview
    hold: bool = False  # what runs on the file server now must not be cut off
    removed: Removed | None = None  # of the item in hand, so that a cut-off still tells what is gone
    aside: str = ""  # where the rest of the item in hand is
    moving: str = ""  # where the item in hand may be, while the answer to its move is not known
    folders: list[Names] = field(
        default_factory=list
    )  # of the whole preview, to see whether names mean people
    sessions: Sessions = field(init=False)

    def __post_init__(self) -> None:
        self.sessions = Sessions(self)


class Stopped(RemoteError):
    """Going on would not be safe, so the rest of the chosen items stays as it is."""


def lost(err: RemoteError) -> bool:
    """The server is gone or refuses the account, so going on makes no sense."""
    return isinstance(err, Stopped) or err.kind in ("auth", "unreachable", "timeout")


# Names ----------------------------------------------------------------------
@dataclass(frozen=True)
class Level:
    """The account names that one folder of a path may stand for."""

    exact: tuple[str, ...] = ()
    twin: str = ""  # the name with its profile version, because an account may really be called lab.v2
    parts: tuple[str, ...] = ()  # such as `user` in DOMAIN.user
    loose: tuple[str, ...] = ()  # parts between other signs. They only ever protect


@dataclass(frozen=True)
class Names:
    levels: tuple[Level, ...]
    person: int  # the level that names the person. The others can only protect

    def all(self) -> Iterator[str]:
        for one in self.levels:
            yield from (*one.exact, *one.parts, *one.loose)
            if one.twin:
                yield one.twin


def names_of(path: str, *more: str) -> Names:
    """Every account name a profile folder may stand for. Too many is safe: any that is in use protects it."""
    folders = [part for part in [*path.split("\\"), *more] if part]
    person = len(folders) - 1
    while person > 0 and _WINDOWS.fullmatch(folders[person]):
        person -= 1
    return Names(tuple(_level(folder) for folder in folders), person)


def _level(folder: str) -> Level:
    exact = dict.fromkeys(sid.upper() for sid in _SID.findall(folder))
    bare = _SID.sub("", folder).strip("_") if exact else folder
    plain = _VERSION.sub("", bare)
    if not plain:
        return Level(tuple(exact))
    exact[plain.casefold()] = None
    parts: dict[str, None] = {}
    loose: dict[str, None] = {}
    for at, char in enumerate(plain):
        if not char.isalnum() and 0 < at < len(plain) - 1:
            into = parts if char in "._@" else loose
            for text in (plain[:at], plain[at + 1 :]):
                into[text.strip(" ,;").casefold()] = None
    known = exact.keys() | {""}
    return Level(
        tuple(exact),
        "" if bare == plain else bare.casefold(),
        tuple(p for p in parts if p not in known),
        tuple(p for p in loose if p not in known | parts.keys()),
    )


def _kind_of_name(name: str) -> tuple[bool, bool, bool]:
    return name.isdigit(), " " in name or "," in name, "@" in name


class Sessions:
    """Who has a session, read again when the answer is older than some seconds."""

    def __init__(self, job: Job) -> None:
        self._job = job
        self._read_at: float | None = None
        self._names: set[str] = set()
        self._host = ""  # the controller that answered last is asked first
        self.known = False
        self.why = ""

    def read(self) -> None:
        self._read_at, self.known, self._names = time.monotonic(), False, set()
        site = self._job.site
        hosts = site.get("controllers") if site.kind == "onprem" else []
        if not hosts:
            self.why = "This site has no Delivery Controller to ask"
            return
        for host in sorted(hosts, key=lambda one: one != self._host):
            self._job.tick()
            try:
                rows = self._job.shell.run(host, "clean_sessions", {}, 300)
            except RemoteError as err:
                if err.kind == "auth":
                    raise
                self.why = f"{host}: {err}"
                continue
            row = next((r for r in rows if r.get("key") == "sessions"), {})
            value = row.get("value")
            if not isinstance(value, dict) or not isinstance(value.get("names"), list):
                self.why = f"{host}: {row.get('error') or 'The list of sessions could not be read'}"
                continue
            for name in value["names"]:
                text = str(name)
                self._names |= {
                    text.casefold(),
                    text.rsplit("\\", 1)[-1].casefold(),
                    text.split("@")[0].casefold(),
                }
            unnamed = value.get("unnamed")
            self._host = host
            if unnamed != 0:
                self.why = f"{unnamed} sessions have no user name"
            elif self._job.elsewhere:
                self.why = f"The site “{self._job.elsewhere}” uses this share too, and its sessions are not looked at"
            else:
                self.known, self.why = True, ""
            return

    def fresh(self) -> None:
        """Before anything is removed. Stops the job when it can no longer be known who is signed in.

        A person who said that nobody is does not switch this off: a name that is known still protects a profile."""
        if self._read_at is None or time.monotonic() - self._read_at > SESSION_SECONDS:
            self.read()
            if self._job.folders:
                self.compare(self._job.folders)  # at the preview perhaps nobody was signed in to compare with
        if not self.known and not self._job.nobody_signed_in:
            raise Stopped("protocol", f"Stopped: it is not known who is signed in. {self.why}")

    def has(self, names: Names) -> bool:
        return any(name.casefold() in self._names for name in names.all())

    def compare(self, folders: Iterable[Names]) -> None:
        """People are signed in, but none has a folder here: then the folders may be named after something else,
        such as a staff number, and a name that is not signed in means nothing."""
        if self.known and self._names and not any(self.has(names) for names in folders):
            self.known = False
            self.why = "People are signed in, but no folder here has the name of one of them"


SIGNED_IN = "Signed in now, so the profile is in use"


# Accounts in the directory ---------------------------------------------------
Answer = Literal["active", "disabled", "missing", "unknown", "unsure"]


@dataclass
class Accounts:
    """What the directory says. `missing_is_sure` is false when an account could exist where nobody looked."""

    found: dict[str, dict[str, Any]] = field(default_factory=dict)
    missing_is_sure: bool = False
    why: str = ""

    def judge(self, names: Names) -> Answer:
        """The person's own folder decides. The folders above it can only protect."""
        said = [self.level(one) for one in names.levels]
        for answer in ("active", "unknown"):
            if answer in said:
                return answer  # type: ignore[return-value]
        if said[names.person] == "disabled":
            # In another domain, someone with the same name may be at work. A SID belongs to one person only.
            sids = [
                self.found.get(n.casefold(), {})
                for n in names.levels[names.person].exact
                if _SID.fullmatch(n)
            ]
            sure = self.missing_is_sure or any(row.get("disabled") for row in sids)
            return "disabled" if sure else "unsure"
        return "unknown" if "disabled" in said else "missing"

    def level(self, one: Level) -> Literal["active", "disabled", "missing", "unknown"]:
        for group, also in ((one.exact, (one.twin,) if one.twin else ()), (one.parts, ()), ((), one.loose)):
            rows = {name: self.found.get(name.casefold()) for name in (*group, *also)}
            if any(r and r.get("enabled") for r in rows.values()):
                return "active"
            if any(
                r is None or r.get("error") or r.get("unclear") or not isinstance(r.get("enabled"), int)
                for r in rows.values()
            ):
                return "unknown"
            disabled = {name for name, r in rows.items() if r and r.get("disabled")}
            if disabled & set(group):
                return "disabled"
            if disabled and group == ():
                return "unknown"
        return "missing"


def ask_accounts(job: Job, wanted: Iterable[Names]) -> Accounts:
    host = job.site.get("domain_controller")
    names = list(dict.fromkeys(name for one in wanted for name in one.all()))
    answer = Accounts(missing_is_sure=bool(names))
    for start in range(0, max(len(names), 1), ACCOUNT_BATCH):
        job.tick()
        batch = names[start : start + ACCOUNT_BATCH]
        rows = job.shell.run(host, "clean_accounts", {"names": batch}, 300)
        forest = next((r for r in rows if r.get("key") == "forest"), {})
        value = forest.get("value") if isinstance(forest.get("value"), dict) else {}
        if value.get("global_catalog") is not True:
            answer.missing_is_sure = False
            answer.why = forest.get("error") or f"{host} does not hold the global catalog"
        elif value.get("outside_trusts") != 0:
            answer.missing_is_sure = False
            answer.why = (
                "The domain trusts other domains outside its forest, and the account may be in one of those"
            )
        for row in rows:
            if "name" in row:
                answer.found[str(row["name"]).casefold()] = row
        job.progress(f"Accounts looked up: {min(start + ACCOUNT_BATCH, len(names))} of {len(names)} names")
    return answer


# Reading and removing trees --------------------------------------------------
@dataclass
class Tree:
    bytes: int = 0
    files: int = 0
    newest: datetime | None = None
    undated: int = 0
    problem: str | None = None  # something could not be read, so the numbers are too low


def measure(job: Job, path: str) -> Tree:
    """Adds up a folder. Links are not followed."""
    tree, waiting = Tree(), [(path, 1)]
    while waiting:
        folder, depth = waiting.pop()
        job.tick()
        if depth > MAX_DEPTH:
            tree.problem = tree.problem or "Not all of it was read: too deep"
            continue
        try:
            for entry in job.share.scan(folder):
                if entry.is_link:
                    continue
                if entry.is_dir:
                    waiting.append((f"{folder}\\{entry.name}", depth + 1))
                    continue
                tree.bytes += entry.size
                tree.files += 1
                if entry.modified is None:
                    tree.undated += 1
                elif tree.newest is None or entry.modified > tree.newest:
                    tree.newest = entry.modified
        except RemoteError as err:
            if lost(err):
                raise
            tree.problem = tree.problem or str(err)
    return tree


@dataclass
class Removed:
    files: int = 0
    bytes: int = 0
    in_use: int = 0
    failed: int = 0
    first_error: str = ""

    def tried(self, action: Callable[[], None]) -> bool:
        try:
            action()
            return True
        except InUse:
            self.in_use += 1
        except RemoteError as err:
            if lost(err):
                raise
            self.failed += 1
            self.first_error = self.first_error or str(err)
        return False

    def result(self, nothing: str) -> Result:
        left = []
        if self.in_use:
            left.append(f"{self.in_use} in use")
        if self.failed:
            left.append(f"{self.failed} could not be removed ({self.first_error})")
        text = f"{self.files} files removed" + (f"; left: {', '.join(left)}" if left else "")
        if not left:
            return Result("done", text if self.files else nothing, self.bytes)
        if self.files:
            return Result("partly", text, self.bytes)
        return Result("failed" if self.failed else "skipped", text, 0)


def empty(job: Job, top: str, out: Removed, links: bool) -> None:
    """Removes everything inside a folder, deepest first. The folder itself stays.

    `links`: remove linked folders too, as links; what they point to is never touched. Otherwise they stay."""
    folders: list[str] = []
    waiting = [top]
    while waiting:
        folder = waiting.pop()
        job.tick()
        if folder != top:
            folders.append(folder)
        entries: list[Entry] = []
        if not out.tried(lambda at=folder, into=entries: into.extend(job.share.scan(at))):  # type: ignore[misc]
            continue
        for entry in entries:
            path = f"{folder}\\{entry.name}"
            if entry.is_link:
                if links:
                    out.tried(lambda at=path: job.share.remove_folder(at))  # type: ignore[misc]
            elif entry.is_dir:
                waiting.append(path)
            else:
                job.tick()
                if out.tried(lambda at=path: job.share.remove_file(at)):  # type: ignore[misc]
                    out.files += 1
                    out.bytes += entry.size
    for folder in reversed(folders):
        job.tick()
        _remove_empty(job, folder, out)


def _remove_empty(job: Job, folder: str, out: Removed) -> None:
    try:
        job.share.remove_folder(folder)
    except NotEmpty:
        pass  # what was left inside has been counted
    except InUse:
        out.in_use += 1
    except RemoteError as err:
        if lost(err):
            raise
        out.failed += 1
        out.first_error = out.first_error or str(err)


def find(job: Job, relative: str, below: str = "") -> Literal["plain", "missing", "link"]:
    """Whether a folder is really inside the share. A link anywhere on the way would lead to another place."""
    folder = job.root + (f"\\{below}" if below else "")
    first = not below
    for part in relative.split("\\"):
        entry = job.share.look(folder, part, root=first)
        first = False
        if entry is None or not entry.is_dir:
            return "missing"
        if entry.is_link:
            return "link"
        folder = f"{folder}\\{part}"
    return "plain"


# Citrix profile folders ------------------------------------------------------
@dataclass
class Found:
    path: str
    stores: list[str]  # its UPM_Profile folders
    problem: str | None = None


def _list(job: Job, path: str, root: bool = False) -> tuple[list[Entry], str | None]:
    job.tick()
    found: list[Entry] = []
    try:
        found.extend(job.share.scan(path, root))
    except RemoteError as err:
        if lost(err) or root:
            raise
        return found, str(err)
    return found, None


def citrix_folders(job: Job) -> Iterator[Found]:
    """Folders that hold a UPM_Profile folder, at most two levels below the share. Anything else is left out."""
    top, _ = _list(job, job.root, root=True)
    others = 0
    for entry in sorted(_folders(top), key=lambda e: e.name.casefold()):
        inside, problem = _list(job, f"{job.root}\\{entry.name}")
        stores = _stores(inside)
        if stores or problem:
            yield Found(entry.name, stores, problem)
            continue
        found = False
        for below in sorted(_folders(inside), key=lambda e: e.name.casefold()):
            path = f"{entry.name}\\{below.name}"
            deeper, problem = _list(job, f"{job.root}\\{path}")
            stores = _stores(deeper)
            if stores or problem:
                found = True
                yield Found(path, stores, problem)
        others += not found
    if others:
        job.notes.append(f"{others} folders hold no Citrix profile and were left out")


def _folders(entries: list[Entry]) -> list[Entry]:
    return [e for e in entries if e.is_dir and not e.is_link and e.name.casefold() not in SYSTEM_FOLDERS]


def _stores(entries: list[Entry]) -> list[str]:
    return sorted(e.name for e in _folders(entries) if e.name.casefold().startswith("upm_profile"))


# 1. Caches ------------------------------------------------------------------
def _cache_paths(job: Job) -> list[str]:
    return [path for key in job.settings["caches"] for path in CACHES[key][1]]


def preview_caches(job: Job) -> Iterator[Item]:
    folders = list(citrix_folders(job))
    job.sessions.compare(names_of(one.path) for one in folders)
    for one in folders:
        names = names_of(one.path)
        if one.problem:
            yield Item(one.path, one.path, "unknown", f"Could not be read: {one.problem}")
            continue
        if job.sessions.has(names):
            yield Item(one.path, one.path, "kept", SIGNED_IN)
            continue
        size = files = 0
        newest: datetime | None = None
        problem: str | None = None
        for store in one.stores:
            for path in _cache_paths(job):
                try:
                    if find(job, path, f"{one.path}\\{store}") != "plain":
                        continue
                    tree = measure(job, f"{job.root}\\{one.path}\\{store}\\{path}")
                except RemoteError as err:
                    if lost(err):
                        raise
                    problem = problem or str(err)
                    continue
                size, files = size + tree.bytes, files + tree.files
                newest = max((t for t in (newest, tree.newest) if t), default=None)
                problem = problem or tree.problem
        if files:
            reason = f"Part could not be read: {problem}" if problem else "Cache files can be removed"
            yield Item(one.path, one.path, "ready", reason, size, files, newest)
        elif problem:
            yield Item(one.path, one.path, "unknown", f"Could not be read: {problem}")
        else:
            yield Item(one.path, one.path, "kept", "Nothing to remove", 0, 0)


def clean_caches(job: Job, item: Item) -> Result:
    names = names_of(item.path)
    where = find(job, item.path)
    if where != "plain":
        return Result("skipped", _not_plain(where))
    entries, problem = _list(job, f"{job.root}\\{item.path}")
    if problem:
        return Result("failed", f"Could not be read: {problem}")
    stores = _stores(entries)
    if not stores:
        return Result("skipped", "It no longer holds a Citrix profile")
    out = job.removed = Removed()
    for store in stores:
        for path in _cache_paths(job):
            # Before each folder, because a person may sign in while a large profile is cleaned.
            job.sessions.fresh()
            if job.sessions.has(names):
                if out.files:
                    return Result("partly", f"{out.files} files removed, then the user signed in", out.bytes)
                return Result("skipped", SIGNED_IN)
            try:
                if find(job, path, f"{item.path}\\{store}") != "plain":
                    continue
            except RemoteError as err:
                if lost(err):
                    raise
                out.failed += 1
                out.first_error = out.first_error or str(err)
                continue
            empty(job, f"{job.root}\\{item.path}\\{store}\\{path}", out, links=False)
    return out.result("Nothing was left to remove")


def _not_plain(where: str) -> str:
    return "It is no longer there" if where == "missing" else "It is a link, so it was left alone"


# 2. Orphaned profiles -------------------------------------------------------
def _cutoff(job: Job) -> datetime:
    return datetime.now(UTC) - timedelta(days=job.settings["inactive_days"])


ACCOUNT_SAYS = {"disabled": "the account is disabled", "missing": "there is no such account"}


def preview_orphans(job: Job) -> Iterator[Item]:
    folders = list(citrix_folders(job))
    names = {one.path: names_of(one.path) for one in folders}
    accounts = ask_accounts(job, names.values())
    job.sessions.compare(names.values())
    said = {path: accounts.judge(own) for path, own in names.items()}
    people = {path: own.levels[own.person] for path, own in names.items()}
    known = {path for path, one in people.items() if accounts.level(one) in ("active", "disabled")}
    if len(known) * 2 < len(said):
        # Then the folder names do not match account names here, and "no such account" would mean nothing.
        accounts.missing_is_sure = False
        accounts.why = f"Only {len(known)} of {len(said)} folder names are accounts in the directory"
        said = {path: accounts.judge(own) for path, own in names.items()}
    kinds = {_kind_of_name(people[path].exact[-1]) for path in known}
    odd = {
        path
        for path, answer in said.items()
        if answer == "missing" and _kind_of_name(people[path].exact[-1]) not in kinds
    }
    if not accounts.missing_is_sure and {"missing", "unsure"} & set(said.values()):
        job.notes.append(
            f"A folder is offered here only if its name holds the SID of a disabled account. {accounts.why}"
        )
    for one in folders:
        item = _orphan(job, one, names[one.path], said[one.path], accounts)
        if one.path in odd and item.state == "ready":
            item.state = "unknown"
            item.reason = (
                "No account was found, but no other folder with a name of this kind is an account either"
            )
        yield item


def _orphan(job: Job, one: Found, names: Names, said: str, accounts: Accounts) -> Item:
    item = Item(one.path, one.path, "kept", "")
    if job.sessions.has(names):
        item.reason = SIGNED_IN
    elif said == "active":
        item.reason = "The account is active"
    elif said == "unknown":
        item.state, item.reason = "unknown", "The directory gave no clear answer about this account"
    elif said == "unsure":
        item.state = "unknown"
        item.reason = f"An account with this name is disabled, but it may be another person's. {accounts.why}"
    elif said == "missing" and not accounts.missing_is_sure:
        item.state, item.reason = "unknown", f"No account was found, but that is not certain. {accounts.why}"
    elif one.problem:
        item.state, item.reason = "unknown", f"Could not be read: {one.problem}"
    else:
        _judge_age(job, item, said)
    return item


def _judge_age(job: Job, item: Item, said: str) -> None:
    tree = measure(job, f"{job.root}\\{item.path}")
    item.bytes, item.files, item.last_write = tree.bytes, tree.files, tree.newest
    if tree.problem:
        item.state, item.reason = "unknown", f"Not all of it could be read: {tree.problem}"
    elif tree.newest is None or tree.undated:
        item.state, item.reason = "unknown", "It cannot be told when it was last used"
    elif tree.newest > _cutoff(job):
        item.reason = f"Used in the last {job.settings['inactive_days']} days, though {ACCOUNT_SAYS[said]}"
    else:
        days = (datetime.now(UTC) - tree.newest).days
        item.state, item.reason = "ready", f"Not used for {days} days, and {ACCOUNT_SAYS[said]}"


def clean_orphans(job: Job, item: Item) -> Result:
    where = find(job, item.path)
    if where != "plain":
        return Result("skipped", _not_plain(where))
    names = names_of(item.path)
    entries, problem = _list(job, f"{job.root}\\{item.path}")
    if problem:
        return Result("failed", f"Could not be read: {problem}")
    stores = _stores(entries)
    if not stores:
        return Result("skipped", "It no longer holds a Citrix profile")
    job.sessions.fresh()
    now = _orphan(job, Found(item.path, stores), names, *_ask_again(job, names))
    if now.state != "ready":
        return Result("skipped", f"Left alone: {now.reason}")
    job.sessions.fresh()  # reading a large profile takes time
    if job.sessions.has(names):
        return Result("skipped", SIGNED_IN)
    delete = job.settings["action"] == "delete"
    aside = _set_aside(job, item, "__deleting" if delete else "")
    if isinstance(aside, Result):
        return aside
    if not delete:
        return Result("done", f"Moved to {aside}")
    job.aside = aside
    out = job.removed = Removed()
    path = f"{job.root}\\{aside}"
    empty(job, path, out, links=True)
    _remove_empty(job, path, out)
    result = out.result("The empty folder was removed")
    if result.outcome != "done":
        result.outcome = "partly"  # it is gone from its place in any case
        result.text += f". The rest is in {aside}"
    return result


def _ask_again(job: Job, names: Names) -> tuple[str, Accounts]:
    accounts = ask_accounts(job, [names])
    return accounts.judge(names), accounts


def _set_aside(job: Job, item: Item, ending: str) -> str | Result:
    """Moves a profile into the archive folder in one step, which Windows refuses while a file in it is open.

    So a profile that is still used is never half deleted. Gives the new path below the share."""
    place = job.share.look(job.root, ARCHIVE, root=True)
    if place is None:
        job.share.make_folder(f"{job.root}\\{ARCHIVE}")
        place = job.share.look(job.root, ARCHIVE, root=True)
    if place is None or not place.is_dir or place.is_link:
        return Result("failed", f"{ARCHIVE} on the share is not an ordinary folder")
    name = f"{item.path.replace(chr(92), '__')}__{datetime.now(UTC):%Y%m%d-%H%M%S}{ending}"
    job.moving = f"{ARCHIVE}\\{name}"
    try:
        job.share.move(f"{job.root}\\{item.path}", f"{job.root}\\{ARCHIVE}\\{name}")
    except InUse:
        job.moving = ""
        return Result("skipped", "A file in it is in use, so nothing was changed")
    except RemoteError as err:
        if lost(err) or err.kind != "denied":
            raise
        job.moving = ""
        return Result("failed", f"Nothing was changed. {err}, or a file in it is in use")
    job.moving = ""
    return f"{ARCHIVE}\\{name}"


# 3. FSLogix containers -------------------------------------------------------
HINDRANCES = {
    "in_use": "In use now",
    "attached": "It is attached on the file server now",
    "difference": "It is a difference disk that depends on another one",
    "beside": "Another disk beside it is in use, so it cannot be told whether that one depends on it",
    "child_disks": "Other disks beside it depend on it, so it must not be changed",
    "read_only": "The file is marked read-only",
    "missing": "It is no longer there",
    "link": "It is a link, so it was left alone",
    "name": "The Windows disk tool may not cope with a letter in its name",
}


def _place(job: Job) -> tuple[str, dict[str, Any]]:
    server, share, *below = job.root[2:].split("\\")
    return server, {"share": share, "below": "\\".join(below)}


def preview_containers(job: Job) -> Iterator[Item]:
    host, place = _place(job)
    least = int(job.settings["least_gb"] * GB)
    job.progress("The file server is listing its containers")
    rows = job.shell.run(host, "clean_containers", place | {"action": "list", "least": least}, LIST_SECONDS)
    if not any(r.get("finished") for r in rows):
        raise RemoteError("script", "The file server's list of containers is not complete")
    for row in rows:
        if "unreadable" in row:
            path = row["unreadable"] or "(the share itself)"
            yield Item(path, "", "unknown", "The folder could not be read")
        if "file" not in row:
            continue
        user = container_user(row["file"])
        item = Item(row["file"], user, "kept", "", int(row["bytes"]), 1, _time(row.get("modified")))
        if item.bytes is not None and item.bytes < least:
            item.reason = f"Smaller than {job.settings['least_gb']:g} GB"
        elif row.get("error") or "hindrance" not in row:
            item.state, item.reason = "unknown", f"Could not be checked: {row.get('error', 'no answer')}"
        elif row["hindrance"]:
            item.reason = HINDRANCES.get(row["hindrance"], "It must be left alone")
        elif job.sessions.has(names_of(row["file"].rpartition("\\")[0] or user, user)):
            item.reason = SIGNED_IN
        else:
            item.state, item.reason = "ready", "Free, and can be shrunk"
        yield item


def _time(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def clean_containers(job: Job, item: Item) -> Result:
    job.sessions.fresh()
    if job.sessions.has(names_of(item.path.rpartition("\\")[0] or item.user, item.user)):
        return Result("skipped", SIGNED_IN)
    host, place = _place(job)
    order = place | {"action": "compact", "file": item.path, "seconds": COMPACT_SECONDS}
    job.hold = True
    try:
        rows = job.shell.run(host, "clean_containers", order, ANSWER_SECONDS)
    except (RemoteError, SignInRefused) as err:
        kind = err.kind if isinstance(err, RemoteError) else "auth"
        if kind in ("script", "missing_tool"):
            raise
        # A refused account is not tried again, because more refusals could lock it.
        state = (
            "The container is not attached there any more"
            if kind != "auth" and _detach(job, host, order)
            else f"Look on {host} whether the container is still attached, and detach it before its user signs in"
        )
        raise Stopped(kind, f"{str(err).rstrip('.')}. {state}") from err
    finally:
        job.hold = False
    row = next((r for r in rows if "outcome" in r), {})
    outcome = row.get("outcome")
    if outcome != "finished":
        failed = outcome is None
        text = "The file server gave no result" if failed else HINDRANCES.get(outcome, "It was left alone")
        return Result("failed" if failed else "skipped", text)
    if row.get("attached") is not False:
        # The user could not sign in with the disk attached, and the next one would end the same way.
        raise Stopped(
            "script",
            f"Stopped: the container is still attached on {host}, or that cannot be told."
            " Detach it there before its user signs in",
        )
    before, after = int(row["before"]), int(row["after"])
    freed = max(0, before - after)
    if row.get("code") is None:
        return Result(
            "failed", f"Stopped after {COMPACT_SECONDS // 60} minutes. The container is free again", freed
        )
    if row.get("code") != 0:
        return Result("failed", f"The Windows disk tool ended with code {row.get('code')}", freed)
    return Result("done", f"{before / GB:.1f} GB before, {after / GB:.1f} GB after", freed)


def _detach(job: Job, host: str, order: dict[str, Any]) -> bool:
    """After a lost answer the disk tool may still run there, so this is tried more than once."""
    for wait in DETACH_WAITS:
        time.sleep(wait)
        try:
            rows = job.shell.run(host, "clean_containers", order | {"action": "detach"}, 120)
        except SignInRefused:
            return False
        except RemoteError as err:
            if err.kind == "auth":
                return False
            continue
        if any(r.get("attached") is False for r in rows):
            return True
    return False


# What the job engine and the page need ---------------------------------------
@dataclass(frozen=True)
class Kind:
    title: str
    engines: tuple[str, ...]  # of the share, as set in the site
    preview: Callable[[Job], Iterator[Item]]
    clean: Callable[[Job, Item], Result]
    on_server: bool = False  # works through remote management on the file server itself


KINDS: dict[str, Kind] = {
    "caches": Kind("Empty caches", ("auto", CPM), preview_caches, clean_caches),
    "orphans": Kind("Profiles of people who left", ("auto", CPM), preview_orphans, clean_orphans),
    "containers": Kind(
        "Shrink FSLogix containers", ("auto", FSLOGIX), preview_containers, clean_containers, on_server=True
    ),
}


def verb(kind: str, settings: dict[str, Any]) -> str:
    """The word a person types to confirm, with the number of items."""
    if kind == "orphans":
        return "delete" if settings["action"] == "delete" else "archive"
    return {"caches": "clean", "containers": "shrink"}[kind]
