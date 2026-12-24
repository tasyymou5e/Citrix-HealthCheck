"""Made-up profile shares: mostly normal profiles, with large, stale, duplicate and unreadable ones."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from app import demo_site
from app.context import Context
from app.demo_site import USERS, Hospital
from app.packs.profiles import ALL, CONTAINERS, ESTATE, INCOMPLETE
from app.packs.profiles_scan import CPM, FSLOGIX, OFFICE, UNKNOWN

SHARES = {FSLOGIX: r"\\SAMPLE-FS01\fslogix$", OFFICE: r"\\SAMPLE-FS01\odfc$", CPM: r"\\SAMPLE-FS01\upm$"}
MB, GB = 1024**2, 1024**3
LEAVERS = range(USERS + 1, USERS + 7)
LARGE = {12: 22.4, 47: 31.7, 58: 17.9}  # user number: GB
DUPLICATES = (5, 13, 44)
UNREADABLE = (21, 63)
REFUSED = "Access is denied"


@dataclass
class Made:
    user: str
    folder: str
    engine: str
    size: int | None
    files: int
    last_write: datetime | None
    largest: tuple[str, int] | None
    cache: int = 0
    containers: tuple[int, int] = (0, 0)
    changed: bool = False
    flags: list[str] = field(default_factory=list)

    @property
    def root(self) -> str:
        return SHARES.get(self.engine, SHARES[CPM])

    @property
    def entity(self) -> str:
        return rf"{self.user}|{self.root}\{self.folder}"


def made(h: Hospital) -> list[Made]:
    """Every profile folder. Each person has the engine of the machines he or she uses."""
    found = []
    for number, person in enumerate(h.people, 1):
        own = FSLOGIX if person.machine.group.code in "CO" else CPM
        engines = [own]
        if number in DUPLICATES:
            engines = [FSLOGIX, CPM]
        if own == FSLOGIX and number % 4 == 0:
            engines.append(OFFICE)
        found += [_profile(h, number, engine) for engine in engines]
    found += [_profile(h, number, FSLOGIX if number % 2 else CPM) for number in LEAVERS]
    old = h.today - timedelta(days=402)
    found.append(Made("Old-Template", "Old-Template", UNKNOWN, 38 * MB, 212, old, ("Files", 30 * MB)))
    return found


def _profile(h: Hospital, number: int, engine: str) -> Made:
    pick, user = h.rng("profile", number, engine), f"sample.user{number:02}"
    folder = user if engine == CPM else f"{user}_S-1-5-21-1000000001-1000000002-1000000003-{2000 + number}"
    if number in UNREADABLE:
        return Made(user, folder, engine, None, 0, None, None, flags=[INCOMPLETE])
    size = int(pick.lognormvariate(1.1, 0.45) * (0.5 if engine == CPM else 1) * GB)
    if number in LARGE and engine != OFFICE:
        size = int(LARGE[number] * GB)
    days: float = pick.uniform(0.1, 6)
    if number in LEAVERS:
        days = pick.uniform(140, 620)
    elif number in DUPLICATES and engine == FSLOGIX:
        days = pick.uniform(95, 180)
    profile = Made(user, folder, engine, size, 1, h.today - timedelta(days=days), None)
    if engine == CPM:
        profile.files = pick.randrange(1800, 14000)
        share, name = pick.uniform(0.3, 0.6), pick.choice(("AppData\\Local", "AppData\\Roaming", "Documents"))
        profile.cache = 2600 * MB if number == 27 else min(int(pick.uniform(60, 700) * MB), size // 3)
        if name == "AppData\\Local":
            profile.cache = min(profile.cache, int(size * share))
        profile.largest = (name, int(size * share))
        if number % 9 == 0:
            profile.containers = (1, size // 4)
            profile.flags.append(CONTAINERS)
        if number == 27:
            profile.size, profile.largest = 6 * GB, ("AppData\\Local", 4 * GB)
    profile.changed = number in LARGE or number % 10 == 0
    return profile


def collect(ctx: Context, h: Hospital) -> None:
    found = made(h)
    for profile in found:
        _record(ctx, profile)
        _report(ctx, profile, h)
    _shares(ctx, found)
    _users(ctx, h, found)
    _hosts(ctx, h, found)


def _record(ctx: Context, p: Made) -> None:
    name, size = p.largest or (None, None)
    ctx.record(
        "profile",
        {
            "root_path": p.root,
            "folder": p.folder,
            "username": p.user,
            "engine": p.engine,
            "size_bytes": p.size,
            "file_count": p.files,
            "last_write": p.last_write,
            "largest_folder": name,
            "largest_folder_bytes": size,
            "flags": p.flags,
            "scanned_at": demo_site.now(),
        },
    )


def _report(ctx: Context, p: Made, h: Hospital) -> None:
    ctx.observe("PRO-01", p.entity, p.engine)
    if p.size is None or p.last_write is None:
        ctx.failed(("PRO-03", "PRO-04"), p.entity, "The profile folder could not be read")
        return
    ctx.observe("PRO-03", p.entity, {"bytes": p.size, "complete": True})
    days = round((h.today - p.last_write) / timedelta(days=1), 1)
    ctx.observe("PRO-04", p.entity, {"days": days, "complete": True})
    if p.engine == CPM and p.largest:
        name, size = p.largest
        ctx.observe("PRO-05", p.entity, {"folder": name, "bytes": size, "complete": True})
        ctx.observe("PRO-06", p.entity, {"folder": name, "bytes": size})
        ctx.observe("PRO-09", p.entity, {"bytes": p.cache, "complete": True})
    if p.containers[0]:
        ctx.observe("PRO-11", p.entity, {"count": p.containers[0], "bytes": p.containers[1]})
    if p.changed:
        before = int(p.size * h.rng("before", p.entity).uniform(0.86, 1.02))
        ctx.observe("PRO-10", p.entity, {"bytes": p.size, "previous_bytes": before, "since": h.ago(7)})


def _shares(ctx: Context, found: list[Made]) -> None:
    for root in SHARES.values():
        here = [p for p in found if p.root == root]
        closed = [p for p in here if p.size is None]
        ctx.observe("PRO-07", root, {"unreadable": len(closed), "read": 1 + len(here) - len(closed)})
        for profile in closed:
            ctx.failed("PRO-07", rf"{root}\{profile.folder}", f"{INCOMPLETE}: {REFUSED}")


def _users(ctx: Context, h: Hospital, found: list[Made]) -> None:
    by_user: dict[str, list[Made]] = defaultdict(list)
    for profile in found:
        by_user[profile.user].append(profile)
    groups = {p.name.split("\\")[1]: p.machine.group.name for p in h.people}
    both = 0
    for user, profiles in by_user.items():
        group = groups.get(user)
        last = h.ago(hours=h.rng("last", user).uniform(2, 60)) if group else None
        ctx.observe(
            "PRO-08",
            user,
            {"matched": group is not None, "delivery_group": group, "last_session": last, "days": 30},
        )
        if len(profiles) < 2:
            continue
        engines = Counter(p.engine for p in profiles)
        count = {"fslogix": engines[FSLOGIX], "office": engines[OFFICE], "cpm": engines[CPM]}
        ctx.observe("PRO-12", user, count)
        both += bool(count["fslogix"] and count["cpm"])
        whole = f"{user}|{ALL}"
        if count["cpm"]:
            ctx.observe("PRO-01", whole, "Both")
        sizes = [p.size for p in profiles if p.size is not None]
        if sizes:
            ctx.observe("PRO-03", whole, {"bytes": sum(sizes), "complete": len(sizes) == len(profiles)})
        else:
            ctx.failed("PRO-03", whole, "No profile folder of this user could be read")
    ctx.observe("PRO-12", ALL, {"users": len(by_user), "both": both})


def _hosts(ctx: Context, h: Hospital, found: list[Made]) -> None:
    hosts = [m for m in h.machines if m.group.multi]
    for machine in hosts:
        ctx.observe("PRO-02", machine.dns, _host(machine.group.code == "O"))
    engines = Counter(p.engine for p in found)
    office = sum(m.group.code == "O" for m in hosts)
    ctx.observe(
        "PRO-01",
        ESTATE,
        {
            "fslogix": engines[FSLOGIX],
            "office": engines[OFFICE],
            "cpm": engines[CPM],
            "unknown": engines[UNKNOWN],
            "hosts": {"read": len(hosts), "fslogix": office, "cpm": len(hosts) - office},
            "source": "Storage+Host",
            "complete": True,
        },
    )


def _host(fslogix: bool) -> dict[str, Any]:
    return {
        "fslogix": "On" if fslogix else "Off",
        "office": "On" if fslogix else "Not set",
        "cpm": "Off" if fslogix else "On",
        "cpm_store": None if fslogix else SHARES[CPM] + r"\%USERNAME%",
        "cpm_container": None,
        "services": {"frxsvc": "Running" if fslogix else "Not installed", "ctxProfile": "Running"},
        "cpm_share": None if fslogix else True,
    }
