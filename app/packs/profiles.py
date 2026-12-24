"""User profile checks: FSLogix containers and Citrix Profile Management folders on file shares."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from app.connect.smb import SmbShare
from app.context import Context
from app.judge import info
from app.logs import carry, timed
from app.models import Check, Judge, Pack, RemoteError, Verdict
from app.packs.monitor_sources import reader
from app.packs.profiles_scan import (
    CPM,
    FSLOGIX,
    OFFICE,
    UNKNOWN,
    Profile,
    Scanner,
    ShareLost,
    TopFolder,
    resolve_profile_user,
)

log = logging.getLogger("citrix_health.smb")

__all__ = ["CHECKS", "INCOMPLETE", "PACKS", "file_size", "previous_sizes", "resolve_profile_user"]

BOTH = frozenset({"onprem", "cloud"})
GB = 1024**3
IDLE_SECONDS = 30 * 60
PROGRESS_SECONDS = 20
LISTED_UNREADABLE = 200
SESSION_DAYS = 30
ALL = "All profiles"
ESTATE = "Whole site"
INCOMPLETE = "Incomplete"
LINKS = "Linked folders not counted"
CONTAINERS = "Citrix containers"
NO_SHARES = "No profile shares are entered for this site"
NOT_ALL = "Not every share or folder could be read"
NO_PROFILES = "No profiles found"
CLOSED = "The inside of a container file is never read"
# Checks that come from the shares. The others say why they have no value.
FROM_SHARES = ("PRO-01", "PRO-03", "PRO-04", "PRO-05", "PRO-07", "PRO-09", "PRO-10", "PRO-11", "PRO-12")


# Judges --------------------------------------------------------------------
def file_size(value: float) -> str:
    if abs(value) >= GB:
        return f"{value / GB:,.1f} GB"
    if abs(value) >= 1024**2:
        return f"{value / 1024**2:,.0f} MB"
    return f"{value / 1024:,.0f} KB"


NAMES = {FSLOGIX: "FSLogix", OFFICE: "FSLogix Office container", CPM: "Citrix Profile Management"}


def judge_engine(value: Any, _t: dict[str, Any]) -> Verdict:
    if isinstance(value, dict):
        return _estate(value) if "cpm" in value else Verdict("info", NO_PROFILES)
    if value == "Both":
        return Verdict("info", "FSLogix and Citrix Profile Management")
    if value not in NAMES:
        return Verdict("unknown", "Nothing in this folder shows which profile engine made it")
    return Verdict("info", NAMES[value])


def _estate(value: dict[str, Any]) -> Verdict:
    hosts = value["hosts"] or {"fslogix": 0, "cpm": 0}
    fslogix = value["fslogix"] + value["office"] + hosts["fslogix"]
    cpm = value["cpm"] + hosts["cpm"]
    if fslogix and cpm:
        label = "Mixed / Hybrid"
    else:
        label = "All FSLogix" if fslogix else "All Citrix CPM" if cpm else "Undetected"
    text = f"{label} ({value['source']})"
    if value["unknown"]:
        text += f". {value['unknown']:,} folders were not recognised"
    if not value["complete"]:
        text += ". Not every share, folder or host could be read"
    return Verdict("info" if fslogix or cpm else "unknown", text)


def judge_host(value: Any, _t: dict[str, Any]) -> Verdict:
    cpm, fslogix, office = (value[k] == "On" for k in ("cpm", "fslogix", "office"))
    notes = []
    if cpm and fslogix:
        notes.append("Citrix Profile Management and FSLogix profiles are both on. Use only one of them")
    if cpm and value["cpm_share"] is False:
        notes.append(
            "Citrix Profile Management is on, but this site has no Citrix profile share. Add the share"
        )
    if notes:
        return Verdict("warning", ". ".join(notes))
    if cpm and value["cpm_share"] is None:
        return Verdict("unknown", "Citrix Profile Management is on, but the shares could not all be checked")
    if cpm and office:
        return Verdict("info", "Hybrid: Citrix Profile Management with FSLogix Office containers")
    if cpm:
        return Verdict("info", "Citrix Profile Management")
    if fslogix:
        return Verdict("info", "FSLogix profiles")
    text = "FSLogix Office containers only" if office else "No profile engine is on"
    if value["cpm"] == "Not found in policy":
        text += ". Citrix Profile Management: not found in policy"
        if value["services"].get("ctxProfile") == "Running":
            text += ", although its service is running"
    return Verdict("info", text)


def judge_size(value: Any, t: dict[str, Any]) -> Verdict:
    limit = float(t["profile_size_warning_gb"])
    text = file_size(value["bytes"])
    if value["bytes"] > limit * GB:
        return Verdict("warning", f"{'' if value['complete'] else 'At least '}{text}, over {limit:g} GB")
    if not value["complete"]:
        return Verdict("unknown", f"At least {text}. Incomplete: some folders could not be read")
    return Verdict("ok", text)


def judge_age(value: Any, t: dict[str, Any]) -> Verdict:
    days = value["days"]
    text = "Written today" if days == 0 else f"Last written {days:,} day{'' if days == 1 else 's'} ago"
    if days < float(t["profile_stale_days"]):
        return Verdict("ok", text)
    if not value["complete"]:
        return Verdict("unknown", f"{text}, but some folders could not be read")
    return Verdict("info", f"{text}: possibly stale. Do not delete a profile because of its age alone")


def judge_largest(value: Any, _t: dict[str, Any]) -> Verdict:
    if value["folder"] is None:
        text = "No known cache folder was found"
    else:
        text = f"{value['folder']}: {file_size(value['bytes'])}"
    if not value["complete"]:
        return Verdict("unknown", f"{text}. Incomplete: some folders could not be read")
    return Verdict("info", text)


def judge_unreadable(value: Any, _t: dict[str, Any]) -> Verdict:
    gone, read = value["unreadable"], value["read"]
    if gone:
        return Verdict("unknown", f"Incomplete: {gone:,} of {gone + read:,} folders could not be read")
    return Verdict("ok", f"All folders were read ({read:,})")


def judge_match(value: Any, _t: dict[str, Any]) -> Verdict:
    if not value["matched"]:
        return Verdict("info", f"No session in the last {value['days']} days")
    group = value["delivery_group"] or "Delivery group not reported"
    return Verdict(
        "info", f"{group}, last session started {value['last_session'][:16].replace('T', ' ')} UTC"
    )


def judge_cache(value: Any, t: dict[str, Any]) -> Verdict:
    text = f"Browser and Teams caches: {file_size(value['bytes'])}"
    if value["bytes"] >= float(t["profile_cache_warning_gb"]) * GB:
        return Verdict("warning", f"{text}. Exclude these caches from the profile")
    if not value["complete"]:
        return Verdict("unknown", f"{text}. Incomplete: some folders could not be read")
    return Verdict("ok", text)


def judge_change(value: Any, _t: dict[str, Any]) -> Verdict:
    change = value["bytes"] - value["previous_bytes"]
    sign = "+" if change > 0 else ""
    return Verdict("info", f"{sign}{file_size(change)} since {value['since'][:10]}")


def judge_containers(value: Any, _t: dict[str, Any]) -> Verdict:
    count = value["count"]
    return Verdict(
        "info", f"{count:,} Citrix container file{'' if count == 1 else 's'}, counted in the profile"
    )


def judge_duplicate(value: Any, _t: dict[str, Any]) -> Verdict:
    if "users" in value:
        text = f"{value['both']:,} of {value['users']:,} users have both an FSLogix and a Citrix profile"
        if value.get("complete", True):
            return Verdict("warning" if value["both"] else "ok", text)
        if value["both"]:
            return Verdict("warning", f"At least {text}")
        return Verdict("unknown", f"{text}. Not every user could be checked")
    if value["cpm"] and value["fslogix"]:
        return Verdict("warning", "This user has an FSLogix profile container and a Citrix profile")
    if value["cpm"] and value["office"]:
        return Verdict("info", "This user has an FSLogix Office container beside a Citrix profile")
    return Verdict("ok", "One profile engine")


# Checks --------------------------------------------------------------------
def _check(number: int, title: str, judge: Judge, value_doc: str, unit: str = "", **limits: Any) -> Check:
    return Check(f"PRO-{number:02}", title, BOTH, judge, unit, value_doc, limits)


ENTITY = "Entity 'user|\\\\server\\share\\folder'. "
CHECKS: tuple[Check, ...] = (
    _check(
        1,
        "Profile engine",
        judge_engine,
        ENTITY
        + "'FSLogix', 'FSLogix ODFC', 'CPM' or 'Unknown'. Entity 'user|All profiles': 'Both', sent only for"
        " a user with both. Entity = the share path, for an empty share: {profiles: 0}. Entity 'Whole site':"
        " {fslogix, office, cpm, unknown: number of profiles; hosts: {read, fslogix, cpm: number of session hosts}"
        " or null when no host was read; source: 'Storage-Only', 'Storage+Host' or 'Host-Only'; complete: bool}",
    ),
    _check(
        2,
        "Host profile engine",
        judge_host,
        "Entity: session host. {fslogix, office: 'On', 'Off' or 'Not set'; cpm: 'On', 'Off' or 'Not found in"
        " policy'; cpm_store, cpm_container: policy value or null; services: {frxsvc, ctxProfile: state or 'Not"
        " installed'}; cpm_share: true, false, or null when not every share could be checked}",
    ),
    _check(
        3,
        "Profile size",
        judge_size,
        ENTITY + "Also 'user|All profiles' for a user with more than one. {bytes: int, complete: bool}."
        " complete false: bytes is only what could be read. A profile that could not be read at all is failed",
        profile_size_warning_gb=15,
    ),
    _check(
        4,
        "Days since last write",
        judge_age,
        ENTITY + "{days: whole days since the newest file was written, complete: bool}",
        "days",
        profile_stale_days=90,
    ),
    _check(
        5,
        "Largest known folder",
        judge_largest,
        ENTITY
        + "Citrix profiles only. {folder: path inside the profile or null, bytes: int, complete: bool}",
    ),
    _check(
        6,
        "Folder breakdown",
        info(lambda v: f"{v['folder']}: {file_size(v['bytes'])}"),
        "Not read in a run. The Profiles page reads one profile on request. {folder: str, bytes: int}",
    ),
    _check(
        7,
        "Unreadable folders",
        judge_unreadable,
        f"Entity: the share path. {{unreadable, read: number of folders}}. Each of the first {LISTED_UNREADABLE}"
        " unreadable folders is also failed, with its full path as entity",
    ),
    _check(
        8,
        "Broker match",
        judge_match,
        "Entity: user name. {matched: bool, delivery_group: str or null, last_session: ISO time in UTC or null,"
        " days: int}. A session counts when it was open at any time in those days. Failed for 'All profiles' when"
        " Citrix Monitor could not be read, and for a user whose folder name may end in a domain name",
    ),
    _check(
        9,
        "Cache growth",
        judge_cache,
        ENTITY + "Citrix profiles only. {bytes: browser and Teams caches, complete: bool}",
        profile_cache_warning_gb=2,
    ),
    _check(
        10,
        "Size change",
        judge_change,
        ENTITY + "{bytes, previous_bytes: int, since: ISO time of the earlier scan}",
    ),
    _check(
        11,
        "CPM VHDX containers",
        judge_containers,
        ENTITY + "Citrix profiles only. {count, bytes: container files}",
    ),
    _check(
        12,
        "Duplicate engines for one user",
        judge_duplicate,
        "Entity: user name, for a user with more than one profile. {fslogix, office, cpm: number of profiles}."
        " Failed when no second engine was seen but something could not be read, or when the folder name may be"
        " another user's name with a domain. Entity 'All profiles': {users, both: number of users; complete:"
        " false when not every user could be checked}",
    ),
)
IDS = tuple(c.id for c in CHECKS)


# Hosts ---------------------------------------------------------------------
def _switch(value: Any, missing: str) -> str:
    return missing if value is None else "On" if str(value).strip() == "1" else "Off"


def _host(rows: list[dict[str, Any]]) -> dict[str, Any]:
    read = {row["key"]: row for row in rows if "key" in row}

    def get(key: str) -> Any:
        row = read.get(key, {"error": "The server did not return it"})
        if "error" in row:
            raise RemoteError("script", f"{key}: {row['error']}")
        return row.get("value")

    office = [_switch(get(key), "Not set") for key in ("odfc_enabled", "odfc_policy_enabled")]
    return {
        "fslogix": _switch(get("fslogix_enabled"), "Not set"),
        "office": next((state for state in ("On", "Off") if state in office), "Not set"),
        "cpm": _switch(get("cpm_active"), "Not found in policy"),
        "cpm_store": get("cpm_store"),
        "cpm_container": get("cpm_container"),
        "services": {name: get(f"service:{name}") for name in ("frxsvc", "ctxProfile")},
    }


def _read_hosts(ctx: Context) -> dict[str, dict[str, Any] | RemoteError]:
    hosts = list(dict.fromkeys(ctx.site.get("sampled_hosts")))
    return dict(ctx.map(lambda host: _host(ctx.ps.run(host, "profile_host")), hosts))


def _report_hosts(ctx: Context, hosts: dict[str, Any], cpm_share: bool | None) -> None:
    if not hosts:
        ctx.na("PRO-02", "Session hosts", "No sampled session hosts are entered for this site")
    for host, found in hosts.items():
        if isinstance(found, RemoteError):
            ctx.failed("PRO-02", host, found)
        else:
            ctx.observe("PRO-02", host, found | {"cpm_share": cpm_share})


# Shares --------------------------------------------------------------------
class _Clock:
    """Notes each folder read, and tells the page now and then how far the scan is."""

    def __init__(self, ctx: Context) -> None:
        self._ctx = ctx
        self.last = self._told = time.monotonic()
        self.idle = False
        self.folders = self.profiles = 0

    def tick(self) -> None:
        self._ctx.check_cancelled()
        if self.idle:
            raise ShareLost(
                "timeout", "No folder could be read for 30 minutes, so the scan of this share stopped"
            )

    def read(self, top: TopFolder) -> None:
        self.profiles += len(top.profiles)

    def folder(self) -> None:
        self.tick()
        now = time.monotonic()
        self.last = now
        self.folders += 1
        if now - self._told >= PROGRESS_SECONDS:
            self._told = now
            self._ctx.progress(f"Read {self.folders:,} folders and {self.profiles:,} profiles so far")


@contextmanager
def _watched(ctx: Context, share: Any, clock: _Clock) -> Iterator[None]:
    """A waiting read cannot see a cancel, so this closes the connection from another thread."""
    done = threading.Event()

    def watch() -> None:
        while not done.wait(0.5):
            if time.monotonic() - clock.last > IDLE_SECONDS:
                clock.idle = True
            if ctx.cancelled or clock.idle:
                share.close()

    thread = threading.Thread(target=carry(watch), name="profile-watch", daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join(5)
        share.close()


class _Totals:
    def __init__(self) -> None:
        self.users: dict[str, list[Profile]] = {}
        self.engines = dict.fromkeys((FSLOGIX, OFFICE, CPM, UNKNOWN), 0)
        self.containers = self.compared = 0
        self.failed_shares = 0
        self.missed = 0  # places that may hold more users: a link, or a folder above the profiles
        self.unread: set[str] = set()  # users with a profile where something unread may hide another engine

    @property
    def found_all(self) -> bool:
        return not (self.failed_shares or self.missed)

    @property
    def whole(self) -> bool:
        """Every profile was found, and nothing unread can hide its engine."""
        return self.found_all and not self.unread

    def add(self, profile: Profile) -> None:
        # Only what the totals need is kept, so a large share does not fill the memory.
        profile.known = {}
        self.users.setdefault(profile.user.casefold(), []).append(profile)
        self.engines[profile.engine] += 1
        if _hidden(profile):
            user = profile.user.casefold()
            self.unread |= {user, user.rpartition(".")[0]} - {""}  # the folder may be "user.DOMAIN"
        self.containers += profile.engine == CPM and profile.containers > 0

    def count(self, engine: str, profiles: list[Profile]) -> int:
        return sum(p.engine == engine for p in profiles)


def _hidden(profile: Profile) -> bool:
    """A part that was not read may show the engine, or a profile container beside an Office container."""
    return profile.engine in (UNKNOWN, OFFICE) and (not profile.folder_complete or profile.links > 0)


def _shares(ctx: Context) -> list[dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    for share in ctx.site.get("profile_shares"):
        path = share["path"].rstrip("\\")
        found.setdefault(path.casefold(), {"path": path, "engine": share.get("engine", "auto")})
    return list(found.values())


def _entity(profile: Profile) -> str:
    return f"{profile.user}|{profile.root}\\{profile.folder}"


def _flags(profile: Profile) -> list[str]:
    wanted = (
        (not profile.folder_complete, INCOMPLETE),
        (profile.links > 0, LINKS),
        (profile.engine == CPM and profile.containers > 0, CONTAINERS),
    )
    return [flag for yes, flag in wanted if yes]


def _record(ctx: Context, profile: Profile) -> None:
    largest, size = profile.largest or (None, None)
    row = {
        "root_path": profile.root,
        "folder": profile.folder,
        "username": profile.user,
        "engine": profile.engine,
        "size_bytes": profile.size,
        "file_count": profile.files,
        "last_write": profile.last_write,
        "largest_folder": largest,
        "largest_folder_bytes": size,
        "flags": _flags(profile),
        "scanned_at": datetime.now(UTC),
    }
    ctx.record("profile", row)


def _report(ctx: Context, profile: Profile, previous: dict[Any, Any] | None, totals: _Totals) -> None:
    entity = _entity(profile)
    if profile.size is None and profile.engine == UNKNOWN:
        ctx.failed("PRO-01", entity, "The profile folder could not be read")
    else:
        ctx.observe("PRO-01", entity, profile.engine)
    if profile.size is None:
        ctx.failed(("PRO-03", "PRO-04"), entity, "The profile folder could not be read")
        return
    ctx.observe("PRO-03", entity, {"bytes": profile.size, "complete": profile.complete})
    if profile.last_write:
        days = max(0, (datetime.now(UTC) - profile.last_write).days)
        ctx.observe("PRO-04", entity, {"days": days, "complete": profile.complete})
    elif profile.files:
        ctx.failed("PRO-04", entity, "The server gave no usable time")
    elif profile.complete:
        ctx.na("PRO-04", entity, "The folder holds no files")
    else:
        ctx.failed("PRO-04", entity, "Incomplete: some folders could not be read")
    if profile.engine == CPM:
        name, size = profile.largest or (None, 0)
        ctx.observe("PRO-05", entity, {"folder": name, "bytes": size, "complete": profile.complete})
        ctx.observe("PRO-09", entity, {"bytes": profile.cache, "complete": profile.complete})
        if profile.containers:
            ctx.observe("PRO-11", entity, {"count": profile.containers, "bytes": profile.container_bytes})
    _change(ctx, profile, entity, previous, totals)


def _change(
    ctx: Context, profile: Profile, entity: str, previous: dict[Any, Any] | None, totals: _Totals
) -> None:
    before = (previous or {}).get((profile.root, profile.folder))
    if not before:
        return
    totals.compared += 1
    if not profile.complete:
        ctx.failed("PRO-10", entity, "Not compared, because some folders could not be read")
        return
    size, since = before
    ctx.observe("PRO-10", entity, {"bytes": profile.size, "previous_bytes": size, "since": since.isoformat()})


def _scan_share(
    ctx: Context,
    share: Any,
    where: dict[str, str],
    clock: _Clock,
    totals: _Totals,
    others: list[str],
    found: dict[str, Any],
) -> None:
    root, previous = where["path"], getattr(ctx, "previous_profiles", None)
    read, gone, profiles = 1, 0, 0
    scanner = Scanner(share, root, where["engine"], ctx.site.get("known_domains"), clock.folder, others)
    for top in scanner.folders():
        for profile in top.profiles:
            profiles += 1
            _record(ctx, profile)
            _report(ctx, profile, previous, totals)
            totals.add(profile)
        totals.missed += 0 if top.profiles else len(top.unreadable)
        for path, reason in top.unreadable:
            gone += 1
            if gone <= LISTED_UNREADABLE and path != root:
                ctx.failed("PRO-07", path, f"{INCOMPLETE}: {reason}")
        read += top.read
        clock.read(top)
        found |= {"folders": read, "unreadable": gone, "profiles": profiles}
    ctx.observe("PRO-07", root, {"unreadable": gone, "read": read})
    if not profiles:
        if gone:
            missing = [i for i in FROM_SHARES if i != "PRO-07"]
            ctx.failed(missing, root, f"{INCOMPLETE}: no profile could be read")
        else:
            ctx.observe("PRO-01", root, {"profiles": 0})
            ctx.na([i for i in FROM_SHARES if i not in ("PRO-01", "PRO-07")], root, NO_PROFILES)


def _scan(ctx: Context, shares: list[dict[str, str]]) -> _Totals:
    totals, clock = _Totals(), _Clock(ctx)
    share = SmbShare(ctx.windows)  # type: ignore[arg-type]
    refused = None
    paths = [where["path"] for where in shares]
    with _watched(ctx, share, clock):
        for number, where in enumerate(shares, 1):
            root = where["path"]
            ctx.progress(f"Reading {root} ({number} of {len(shares)})")
            try:
                if refused:
                    raise RemoteError("auth", f"Not tried, because {refused} refused the account")
                # Totals only: a folder name is a person's name.
                with timed(log, f"Reading of {root}", logging.INFO, share=root) as found:
                    _scan_share(ctx, share, where, clock, totals, paths, found)
            except RemoteError as err:
                ctx.check_cancelled()
                totals.failed_shares += 1
                ctx.failed(FROM_SHARES, root, err)
                refused = refused or (root if err.kind == "auth" else None)
                clock.idle, clock.last = False, time.monotonic()
    return totals


# After the scan ------------------------------------------------------------
def _stem(key: str, totals: _Totals) -> str:
    """The name before the last dot, when this Citrix folder may be "user.DOMAIN". Else an empty text."""
    stem = key.rpartition(".")[0]
    return stem if stem and all(p.engine in (CPM, UNKNOWN) for p in totals.users[key]) else ""


def _domain_advice(user: str, other: str = "") -> str:
    """For the row of `user`, or for the row of `other`, the name without the ending."""
    stem, _, ending = user.rpartition(".")
    return (
        f"This may be the same person as {user if other else stem}. If {ending} is a Windows domain, enter it under"
        " Known Windows domains"
    )


def _maybe_same(totals: _Totals) -> dict[str, str]:
    """Users whose second engine may be under another name, with the reason. Names in lower case."""
    found: dict[str, str] = {}
    for key, profiles in totals.users.items():
        stem = _stem(key, totals)
        other = totals.users.get(stem, [])
        if totals.count(CPM, profiles) and totals.count(FSLOGIX, other) and not totals.count(CPM, other):
            found[key] = _domain_advice(profiles[0].user)
            found[stem] = _domain_advice(profiles[0].user, stem)
    return found


def _report_users(ctx: Context, totals: _Totals) -> None:
    both = 0
    maybe = _maybe_same(totals)
    for key, profiles in totals.users.items():
        user = profiles[0].user
        count = {
            name: totals.count(engine, profiles)
            for name, engine in (("fslogix", FSLOGIX), ("office", OFFICE), ("cpm", CPM))
        }
        proven = bool(count["fslogix"] and count["cpm"])
        both += proven
        if key in maybe and not proven:
            ctx.failed("PRO-12", user, maybe[key])
        if len(profiles) < 2:
            continue
        # One unread folder of somebody else says nothing about this user.
        if proven or totals.found_all and key not in totals.unread and key not in maybe:
            ctx.observe("PRO-12", user, count)
        elif key not in maybe:
            ctx.failed(
                "PRO-12", user, "No second engine was seen, but not every share or folder could be read"
            )
        if count["cpm"] and (count["fslogix"] or count["office"]):
            ctx.observe("PRO-01", f"{user}|{ALL}", "Both")
        known = [p.size for p in profiles if p.size is not None]
        if known:
            complete = len(known) == len(profiles) and all(p.folder_complete for p in profiles)
            ctx.observe("PRO-03", f"{user}|{ALL}", {"bytes": sum(known), "complete": complete})
        else:
            ctx.failed("PRO-03", f"{user}|{ALL}", "No profile folder of this user could be read")
    if totals.users:
        ctx.observe(
            "PRO-12", ALL, {"users": len(totals.users), "both": both, "complete": totals.whole and not maybe}
        )


def _report_empty(ctx: Context, totals: _Totals) -> None:
    """Says why a check has no value, when profiles were read but none of them has it."""
    if not totals.users:
        return
    if not totals.engines[CPM]:
        if totals.whole:
            ctx.na(("PRO-05", "PRO-09"), ALL, f"No Citrix profile was found. {CLOSED}")
        else:
            ctx.failed(("PRO-05", "PRO-09"), ALL, f"No Citrix profile was found. {NOT_ALL}")
    if not totals.containers:
        if totals.whole:
            ctx.na("PRO-11", ALL, "No Citrix container files were found")
        else:
            ctx.failed("PRO-11", ALL, f"No Citrix container files were found. {NOT_ALL}")
    if not totals.compared:
        first = getattr(ctx, "previous_profiles", None) is not None
        text = (
            "No earlier scan to compare with"
            if first
            else "See the Profiles page, which compares with the last scan"
        )
        ctx.na("PRO-10", ALL, text)


def _report_estate(ctx: Context, totals: _Totals | None, hosts: dict[str, Any]) -> None:
    good = [h for h in hosts.values() if not isinstance(h, RemoteError)]
    engines = totals.engines if totals else dict.fromkeys((FSLOGIX, OFFICE, CPM, UNKNOWN), 0)
    signals = {
        "read": len(good),
        "fslogix": sum("On" in (h["fslogix"], h["office"]) for h in good),
        "cpm": sum(h["cpm"] == "On" for h in good),
    }
    value = {
        "fslogix": engines[FSLOGIX],
        "office": engines[OFFICE],
        "cpm": engines[CPM],
        "unknown": engines[UNKNOWN],
        "hosts": signals if good else None,
        "source": "Host-Only" if totals is None else "Storage+Host" if good else "Storage-Only",
        "complete": len(good) == len(hosts) and (totals is None or totals.whole),
    }
    if totals is None and not good:
        ctx.failed("PRO-01", ESTATE, "No session host could be read, and no profile shares are entered")
    else:
        ctx.observe("PRO-01", ESTATE, value)


def _last_sessions(ctx: Context) -> dict[str, tuple[str, str | None]]:
    """The newest session of each user, of those open at any time in the period. No end date means still open."""
    since = (datetime.now(UTC) - timedelta(days=SESSION_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    query = (
        f"Sessions?$filter=EndDate ge {since} or EndDate eq null&$select=StartDate"
        "&$expand=User($select=UserName),Machine($select=Name;$expand=DesktopGroup($select=Name))"
    )
    found: dict[str, tuple[str, str | None]] = {}
    for row in reader(ctx)(query):
        user = str((row.get("User") or {}).get("UserName") or "").casefold()
        start = str(row.get("StartDate") or "")
        if user and start and start > found.get(user, ("", None))[0]:
            group = ((row.get("Machine") or {}).get("DesktopGroup") or {}).get("Name")
            found[user] = (start, group or None)
    return found


def _report_match(ctx: Context, totals: _Totals) -> None:
    if not totals.users:
        if totals.whole:
            ctx.na("PRO-08", ALL, "No profile was found, so there is no user to look up")
        else:
            ctx.failed("PRO-08", ALL, "No profile could be read, so there is no user to look up")
        return
    ctx.progress("Looking up the users in Citrix Monitor")
    try:
        sessions = _last_sessions(ctx)
    except RemoteError as err:
        ctx.failed("PRO-08", ALL, f"Unavailable. Citrix Monitor could not be read: {err}")
        return
    for key, profiles in totals.users.items():
        start, group = sessions.get(key, (None, None))
        if start is None and _stem(key, totals) in sessions:
            ctx.failed("PRO-08", profiles[0].user, _domain_advice(profiles[0].user))
            continue
        ctx.observe(
            "PRO-08",
            profiles[0].user,
            {
                "matched": start is not None,
                "delivery_group": group,
                "last_session": start,
                "days": SESSION_DAYS,
            },
        )


def collect(ctx: Context) -> None:
    shares = _shares(ctx)
    ctx.na("PRO-06", ALL, "Open one profile on the Profiles page to see its largest folders")
    hosts = _read_hosts(ctx)
    if not shares:
        ctx.na([i for i in FROM_SHARES if i != "PRO-01"] + ["PRO-08"], ALL, NO_SHARES)
        _report_hosts(ctx, hosts, False)
        if hosts:
            _report_estate(ctx, None, hosts)
        else:
            ctx.na("PRO-01", ESTATE, NO_SHARES)
        return
    named = any(s["engine"] == CPM for s in shares)
    if named:
        _report_hosts(ctx, hosts, True)
    totals = _scan(ctx, shares)
    if not named:
        _report_hosts(ctx, hosts, True if totals.engines[CPM] else False if totals.whole else None)
    _report_users(ctx, totals)
    _report_empty(ctx, totals)
    _report_estate(ctx, totals, hosts)
    _report_match(ctx, totals)


PACKS: tuple[Pack, ...] = (
    Pack(
        "profiles",
        "User profiles",
        "Sizes and problems of FSLogix and Citrix profiles on your file shares. A large share can take hours.",
        IDS,
        collect,
    ),
)


def previous_sizes(
    conn: psycopg.Connection[Any], site_id: int, before: datetime
) -> dict[tuple[str, str], tuple[int, datetime]]:
    """(root_path, folder) -> (bytes, when), from the newest complete reading before a time."""
    rows = conn.execute(
        "SELECT DISTINCT ON (root_path, folder) root_path, folder, size_bytes, scanned_at FROM profiles"
        " WHERE site_id = %s AND scanned_at < %s AND size_bytes IS NOT NULL AND NOT (%s = ANY (flags))"
        " ORDER BY root_path, folder, scanned_at DESC",
        (site_id, before, INCOMPLETE),
    ).fetchall()
    return {(r["root_path"], r["folder"]): (r["size_bytes"], r["scanned_at"]) for r in rows}
