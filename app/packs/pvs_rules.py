"""What the PVS readings mean. Every limit is a threshold that can be changed per site."""

from __future__ import annotations

from collections.abc import Callable
from fnmatch import fnmatchcase
from typing import Any

from app.judge import equals, info, show
from app.models import Judge, Status, Verdict

GB = 1024**3
MB = 1024**2
CACHE_TYPES = {
    0: "Private mode (read/write)",
    1: "Cache on PVS server disk",
    3: "Cache in device RAM",
    4: "Cache on device hard disk",
    7: "Cache on PVS server disk, persistent",
    8: "Cache on device hard disk, persistent",
    9: "Cache in device RAM with overflow to hard disk",
    10: "Private mode (read/write), async",
    11: "Cache on PVS server disk, persistent, async",
    12: "Cache in device RAM with overflow to hard disk, async",
}
CACHE_STATES: dict[int, Status] = {
    9: "ok",
    12: "ok",
    4: "ok",
    3: "warning",
    0: "error",
    10: "error",
    1: "error",
    7: "error",
    11: "error",
    8: "error",
}
AFFINITY: dict[int, tuple[Status, str]] = {
    0: ("ok", "None: the least busy server is used"),
    1: ("ok", "Best effort"),
    2: ("warning", "Fixed: only servers in the same subnet are used"),
}

text_or_not_set: Judge = info(lambda value: show(value) if value != "" else "Not set")


def count(noun: str) -> Judge:
    return info(lambda n: f"{n} {noun}" if n == 1 else f"{n} {noun}s")


def is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def not_a_number(value: Any) -> Verdict:
    return Verdict("unknown", f"Not a number: {show(value)}")


def cache_label(value: int) -> str:
    return CACHE_TYPES.get(value, f"Unlisted type {value}")


def snapin(value: Any, _t: dict[str, Any]) -> Verdict:
    if value["available_on"]:
        return Verdict("ok", f"Available on {show(value['available_on'])}")
    if value["missing_on"]:
        return Verdict(
            "error", f"Not available on {show(value['missing_on'])}. Install the PVS console there"
        )
    return Verdict("unknown", "No server was checked")


def server_active(value: Any, _t: dict[str, Any]) -> Verdict:
    if not is_count(value):
        return not_a_number(value)
    if value == 1:
        return Verdict("ok", "Active")
    text = "PVS cannot tell whether this server is active" if value == 2 else "Not active"
    return Verdict("error", text)


def server_devices(value: Any, t: dict[str, Any]) -> Verdict:
    if not is_count(value):
        return not_a_number(value)
    if value >= t["pvs_server_min_devices"]:
        return Verdict("ok", f"{value} active")
    return Verdict("warning", f"{value} active" if value else "No devices on this server")


def replication(value: Any, _t: dict[str, Any]) -> Verdict:
    """The worst version decides."""
    if not isinstance(value, list) or not value:
        return Verdict("unknown", "No versions were returned")
    bad = [show(v["version"]) for v in value if v["good"] is False]
    if bad:
        return Verdict("error", f"Not up to date on every server: version {', '.join(bad)}")
    unread = [show(v["version"]) for v in value if v["good"] is not True]
    if unread:
        return Verdict("unknown", f"No state was returned for version {', '.join(unread)}")
    return Verdict("ok", f"Up to date on every server ({len(value)} checked)")


def configured_cache(value: Any, _t: dict[str, Any]) -> Verdict:
    if not is_count(value):
        return not_a_number(value)
    return Verdict(CACHE_STATES.get(value, "unknown"), cache_label(value))


def load_balancing(value: Any, _t: dict[str, Any]) -> Verdict:
    if not is_count(value):
        return not_a_number(value)
    return Verdict(*AFFINITY.get(value, ("unknown", f"Unlisted setting {value}")))


def fixed_server(value: Any, _t: dict[str, Any]) -> Verdict:
    if not isinstance(value, str):
        return Verdict("unknown", "PVS did not say whether this vDisk is tied to one server")
    if value:
        return Verdict("error", f"No load balancing: tied to {value}")
    return Verdict("ok", "Not tied to one server")


def ping(value: Any, _t: dict[str, Any]) -> Verdict:
    if show(value).casefold() == "success":
        return Verdict("ok", "Replied")
    return Verdict("unknown", f"No reply ({show(value)}). Ping may be blocked")


def retries(value: Any, t: dict[str, Any]) -> Verdict:
    """Above a limit counts. A low number is information, not a pass."""
    if not is_count(value):
        return not_a_number(value)
    text = "1 retry" if value == 1 else f"{value} retries"
    if value > t["pvs_retries_error_above"]:
        return Verdict("error", text)
    return Verdict("warning" if value > t["pvs_retries_warning_above"] else "info", text)


def retry_text(value: Any) -> str:
    text = f"Retries: {value['retries']}"
    percent = value["ram_cache_percent"]
    return text if percent is None else f"{text}; RAM cache used: {percent}%"


def readable(value: Any, _t: dict[str, Any]) -> Verdict:
    return Verdict("info", "Readable") if value is True else Verdict("unknown", "Not readable")


def cache_in_use(value: Any, _t: dict[str, Any]) -> Verdict:
    """Types 3, 4 and 9 (12) have their own checks, so here they are information only."""
    if not is_count(value):
        return not_a_number(value)
    return Verdict("info" if value in (3, 4, 9, 12) else "warning", cache_label(value))


def cache_file(value: Any, t: dict[str, Any]) -> Verdict:
    if not is_count(value):
        return not_a_number(value)
    limit = float(t["pvs_target_cache_max_gb"]) * GB
    if limit <= 0:
        return Verdict("unknown", "The largest cache size must be above 0")
    percent = value / limit * 100
    text = f"{value / GB:.2f} GB, {percent:.0f}% of {show(t['pvs_target_cache_max_gb'])} GB"
    if percent >= t["pvs_target_cache_error_percent"]:
        return Verdict("error", text)
    return Verdict("warning" if percent >= t["pvs_target_cache_warning_percent"] else "ok", text)


def size(unit: int, label: str, suffix: str = "") -> Callable[[Any, dict[str, Any]], Verdict]:
    def judge(value: Any, _t: dict[str, Any]) -> Verdict:
        if not is_count(value):
            return not_a_number(value)
        return Verdict("info", f"{value // unit:,} {label}{suffix}")

    return judge


def _disk_name(name: str) -> str:
    text = name.strip().casefold()
    for ending in (".vhdx", ".avhdx", ".vhd", ".avhd"):
        text = text.removesuffix(ending)
    return text


def default_image(value: Any, t: dict[str, Any]) -> Verdict:
    """The public script never showed a mismatch as a fault, so it is information here, never green."""
    wanted = str(t["pvs_default_vdisk"]).strip()
    if not wanted:
        return Verdict("not_applicable", "No default vDisk is set for this site")
    if fnmatchcase(_disk_name(value), _disk_name(wanted)):
        return Verdict("ok", f"Uses the default vDisk ({value})")
    return Verdict("info", f"Uses {value}, not the default vDisk {wanted}")


def collection(value: Any, _t: dict[str, Any]) -> Verdict:
    devices = f"{value['devices']} device" + ("" if value["devices"] == 1 else "s")
    return Verdict("info", f"{'Included' if value['included'] else 'Left out by the filter'}, {devices}")


def service(value: Any, t: dict[str, Any]) -> Verdict:
    return equals("Running")(value, t)


def rounded(judge: Judge) -> Judge:
    """Round to a whole number before judging, as the public scripts do for processor load."""

    def rounding(value: Any, t: dict[str, Any]) -> Verdict:
        is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
        return judge(round(value) if is_number else value, t)

    return rounding
