"""The clean-ups on the sample site. Nothing is touched anywhere: the numbers come from the made-up profiles."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

from app import demo_profiles
from app.cleanup_work import ARCHIVE, CACHES, GB, HINDRANCES, SIGNED_IN, Item, Result
from app.demo_site import Hospital
from app.models import Site
from app.packs.profiles_scan import CPM, FSLOGIX

SHARE = {"caches": CPM, "orphans": CPM, "containers": FSLOGIX}


def items(site: Site, kind: str, settings: dict[str, Any]) -> Iterator[Item]:
    judge = {"caches": _cache, "orphans": _orphan, "containers": _container}[kind]
    for n, one in enumerate(p for p in demo_profiles.made(Hospital(site)) if p.engine == SHARE[kind]):
        yield judge(n, one, settings)


def _cache(n: int, one: demo_profiles.Made, settings: dict[str, Any]) -> Item:
    item = Item(one.folder, one.user, "kept", "", None, None, one.last_write)
    share = len(settings["caches"]) / len(CACHES)
    if one.size is None:
        item.state, item.reason = "unknown", "Could not be read: The account may not open this folder"
    elif n % 9 == 0:
        item.reason = SIGNED_IN
    elif not one.cache:
        item.reason, item.bytes, item.files = "Nothing to remove", 0, 0
    else:
        item.state, item.reason = "ready", "Cache files can be removed"
        item.bytes, item.files = int(one.cache * share), max(1, int(one.files * share) // 4)
    return item


def _orphan(n: int, one: demo_profiles.Made, settings: dict[str, Any]) -> Item:
    item = Item(one.folder, one.user, "kept", "The account is active")
    if n % 9 == 0:
        item.reason = SIGNED_IN
    elif one.last_write is None:
        item.state, item.reason = "unknown", "The directory gave no clear answer about this account"
    elif one.last_write < datetime.now(UTC) - timedelta(days=45):
        item.bytes, item.files, item.last_write = one.size, one.files, one.last_write
        days = (datetime.now(UTC) - one.last_write).days
        if days < settings["inactive_days"]:
            item.reason = f"Used in the last {settings['inactive_days']} days, though the account is disabled"
        else:
            item.state, item.reason = "ready", f"Not used for {days} days, and the account is disabled"
    return item


def _container(n: int, one: demo_profiles.Made, settings: dict[str, Any]) -> Item:
    path = f"{one.folder}\\Profile_{one.user}.VHDX"
    item = Item(path, one.user, "kept", "", one.size, 1, one.last_write)
    if one.size is None:
        item.state, item.reason, item.files = "unknown", "The folder could not be read", None
    elif one.size < settings["least_gb"] * GB:
        item.reason = f"Smaller than {settings['least_gb']:g} GB"
    elif n % 4 == 0:
        item.reason = HINDRANCES["in_use"]
    else:
        item.state, item.reason = "ready", "Free, and can be shrunk"
    return item


def result(kind: str, settings: dict[str, Any], item: Item) -> Result:
    size = item.bytes or 0
    if kind == "containers":
        freed = size * (20 + size % 25) // 100
        return Result("done", f"{size / GB:.1f} GB before, {(size - freed) / GB:.1f} GB after", freed)
    if kind == "orphans" and settings["action"] == "archive":
        return Result("done", f"Moved to {ARCHIVE}\\{item.path}__{datetime.now(UTC):%Y%m%d-%H%M%S}")
    if kind == "caches" and size % 7 == 0:
        return Result("partly", f"{item.files} files removed; left: 2 in use", size * 9 // 10)
    return Result("done", f"{item.files} files removed", size)
