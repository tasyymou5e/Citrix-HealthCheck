"""How the infrastructure values are judged. A value that makes no sense is unknown, never good."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from app.judge import show
from app.models import Judge, Status, Verdict

Limits = dict[str, Any]
EDITIONS = {"PLT": "Premium", "ENT": "Advanced", "ADV": "Advanced", "STD": "Standard", "APP": "App"}
BLANK = "Not set"


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _some(count: float, unit: str) -> str:
    return f"{count:g} {unit}{'' if count == 1 else 's'}"


def _unexpected(value: Any) -> Verdict:
    return Verdict("unknown", f"Unexpected value: {show(value)}")


def text_or(blank: str = BLANK) -> Judge:
    """For information. An empty value was read, and is shown as `blank`."""
    return lambda value, _t: Verdict("info", show(value) if value not in ("", [], {}) else blank)


def edition(value: Any, _t: Limits) -> Verdict:
    label = EDITIONS.get(str(value).upper())
    return Verdict("info", f"{label} ({value})" if label else show(value) or BLANK)


# Site and servers ------------------------------------------------------------
def required_ports(value: Any, t: Limits) -> Verdict:
    needed = [port for port in ("80", "443") if t[f"controller_port_{port}_required"]]
    if any(not isinstance(value.get(port), bool) for port in needed):
        return _unexpected(value)
    closed = [port for port in needed if not value[port]]
    if closed:
        return Verdict("error", f"No connection on port {' and '.join(closed)}")
    working = [port for port, answered in value.items() if answered]
    return Verdict("ok", f"Connected on port {' and '.join(working)}" if working else "No port is required")


def change(value: Any, _t: Limits) -> Verdict:
    who = value.get("user") or "An unknown user"
    return Verdict(
        "info",
        f"{who} changed {value['property']} on {value['target']} ({value['target_type']})"
        f" from {value['previous_value'] or 'blank'} to {value['new_value'] or 'blank'}",
    )


def ping(value: Any, _t: Limits) -> Verdict:
    return Verdict("ok" if value == "Success" else "unknown", show(value))


def xdping(value: Any, _t: Limits) -> Verdict:
    if not isinstance(value, str):
        return _unexpected(value)
    if value.startswith("HTTP/1.1 100 Continue"):
        return Verdict("ok", "The registration service answers")
    return Verdict("error", f"The registration service does not answer as it should: {value}")


def crowdstrike(value: Any, _t: Limits) -> Verdict:
    problems = [
        f"{part}: {value[part]}" for part in ("service", "driver") if value[part].casefold() != "running"
    ]
    if not value["agent_id"]:
        problems.append("agent ID: missing")
    return Verdict("warning", "; ".join(problems)) if problems else Verdict("ok", "Running")


def logical_processors(value: Any, t: Limits) -> Verdict:
    if not _is_number(value) or value < 1:
        return _unexpected(value)
    return Verdict("info" if value >= t["server_logical_processors_minimum"] else "warning", f"{value:g}")


def installed_memory(value: Any, t: Limits) -> Verdict:
    if not _is_number(value) or value <= 0:
        return _unexpected(value)
    status: Status = "info"
    if value < t["server_memory_error_gb"]:
        status = "error"
    elif value < t["server_memory_warning_gb"]:
        status = "warning"
    return Verdict(status, f"{value:g} GB")


def uptime(value: Any, t: Limits) -> Verdict:
    if not _is_number(value) or value < 0:
        return _unexpected(value)
    recent = value < t["server_uptime_minimum_days"]
    return Verdict(
        "warning" if recent else "ok", _some(value, "day") + (", restarted recently" if recent else "")
    )


# Licensing -------------------------------------------------------------------
def moment(value: Any) -> datetime | None:
    """The date in an ISO 8601 text, in UTC. None when it is not a believable date."""
    try:
        found = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if not 1990 <= found.year < 9000:
        return None
    return found.replace(tzinfo=UTC) if found.tzinfo is None else found.astimezone(UTC)


def _expiry_status(value: datetime, warn_days: float, error_days: float) -> tuple[Status, str]:
    left = value - datetime.now(UTC)
    if left.total_seconds() < 0:
        return "error", f"{value:%Y-%m-%d}, expired"
    status: Status = "error" if left.days <= error_days else "warning" if left.days <= warn_days else "ok"
    return status, f"{value:%Y-%m-%d}, {_some(left.days, 'day')} left"


def expires(warn: str, error: str, blank: Status, blank_text: str) -> Judge:
    """Days until a date, against two limits. "" means there is no date, and is given the status `blank`."""

    def judge(value: Any, t: Limits) -> Verdict:
        if value == "":
            return Verdict(blank, blank_text)
        date = moment(value)
        if date is None:
            return Verdict("unknown", f"Not a date that can be read: {show(value)}")
        return Verdict(*_expiry_status(date, t[warn], t[error]))

    return judge


def support_date(value: Any, _t: Limits) -> Verdict:
    if value == "":
        return Verdict("info", "No date")
    date = moment(value)
    if date is None:
        return Verdict("unknown", f"Not a date that can be read: {show(value)}")
    expired = date < datetime.now(UTC)
    return Verdict("error" if expired else "info", f"{date:%Y-%m-%d}" + (", expired" if expired else ""))


def minimum_support_date(value: Any, _t: Limits) -> Verdict:
    date = moment(value)
    if value and date is None:
        return Verdict("unknown", f"Not a date that can be read: {show(value)}")
    text = f"Support must cover {date:%Y-%m-%d}. This is not an expiry date" if date else "No date"
    return Verdict("info", text)


def expiry_alert(value: Any, t: Limits) -> Verdict:
    """The worst of several dates. Blank and unreadable dates are skipped, as each has its own check."""
    dates = {product: moment(date) for product, date in value.items()}
    judged = {
        product: _expiry_status(date, t["license_expiry_warning_days"], t["license_expiry_error_days"])
        for product, date in dates.items()
        if date
    }
    if not judged:
        return Verdict("info", "No licence has an expiry date")
    for level in ("error", "warning"):
        named = [f"{product}: {text}" for product, (status, text) in judged.items() if status == level]
        if named:
            return Verdict(level, "; ".join(named))  # type: ignore[arg-type]
    return Verdict("ok", "Nothing to flag")


def _contracted(value: Any, t: Limits) -> float:
    """The licences bought. The activation service can report twice as many, so then it is half."""
    double = value["source"] == "las" and t["license_las_counts_double"]
    return value["quantity"] / 2 if double else value["quantity"]


def quantity(value: Any, t: Limits) -> Verdict:
    total = value["quantity"]
    if not _is_number(total):
        return _unexpected(value)
    real = _contracted(value, t)
    return Verdict("info", f"{total:g}" + (f", twice the contracted {real:g}" if real != total else ""))


def in_use(value: Any, t: Limits) -> Verdict:
    used, total = value["in_use"], value["quantity"]
    if not _is_number(used) or not _is_number(total):
        return _unexpected(value)
    real = _contracted(value, t)
    text = f"{used:g} of {real:g}"
    if real > 0 and used >= real:
        return Verdict("error", f"{text}, none left")
    if real > 0 and used >= int(real * t["license_in_use_warning_percent"] / 100):
        return Verdict("warning", text)
    return Verdict("info", text)


def pool_in_use(value: Any, _t: Limits) -> Verdict:
    used, total = value["in_use"], value["quantity"]
    if not _is_number(used) or not _is_number(total):
        return _unexpected(value)
    full = total > 0 and used >= total
    return Verdict("error" if full else "info", f"{used:g} of {total:g}" + (", none left" if full else ""))


def available(value: Any, _t: Limits) -> Verdict:
    free, total = value["available"], value["quantity"]
    if not _is_number(free) or not _is_number(total):
        return _unexpected(value)
    return Verdict("error" if free <= 0 < total else "ok", f"{free:g} of {total:g} available")


def grace_period(value: Any, _t: Limits) -> Verdict:
    if value in ("", False):
        return Verdict("ok", "No")
    return Verdict("error", "Yes. The site is running on its licence grace period")


def grace_hours(value: Any, _t: Limits) -> Verdict:
    return Verdict("info", "n/a") if value in ("", "n/a") else Verdict("warning", f"{show(value)} hours left")


def las_connected(value: Any, _t: Limits) -> Verdict:
    if not value["uses_las"]:
        return Verdict("unknown", "This site does not report using the License Activation Service")
    status, reached = value["status"], value["server_answers"]
    if reached is False:
        return Verdict("error", "The licence server does not answer")
    if status.casefold() == "ok":
        return Verdict("ok", "Connected")
    if reached is None and status.casefold() == "notconnected":
        return Verdict("error", "Not connected")
    return Verdict("warning", f"The controller reports: {status or 'no status'}")


def activation(value: Any, _t: Limits) -> Verdict:
    if value in ("", "N/A"):
        return Verdict("info", "Not applicable")
    return Verdict("ok" if str(value).casefold() == "activated" else "warning", show(value))


def double_count(value: Any, t: Limits) -> Verdict:
    if not t["license_las_counts_double"]:
        return Verdict("info", "Off. Quantities are used as reported")
    return Verdict("info", f"On. {value:g} reported licences are judged as {value / 2:g} contracted")


# Catalogs and groups ----------------------------------------------------------
def waiting_machines(value: Any, _t: Limits) -> Verdict:
    return (
        Verdict("info" if value == 0 else "warning", show(value)) if _is_number(value) else _unexpected(value)
    )


def image_path(value: Any, _t: Limits) -> Verdict:
    """`XDHyp:\\HostingUnits\\Host\\Golden.vm\\Base.snapshot` is shown as `Golden > Base`."""
    path = re.sub(r"^XDHyp:[\\/]HostingUnits[\\/][^\\/]+[\\/]", "", str(value), flags=re.IGNORECASE)
    parts = [re.sub(r"\.(vm|snapshot|template)$", "", p, flags=re.I) for p in re.split(r"[\\/]", path) if p]
    return Verdict("info", " > ".join(parts) or BLANK)


def image_age(value: Any, t: Limits) -> Verdict:
    date = moment(value)
    if date is None:
        return Verdict("unknown", f"Not a date that can be read: {show(value) or 'blank'}")
    days = (datetime.now(UTC) - date).days
    old = days > t["master_image_maximum_age_days"]
    return Verdict("warning" if old else "info", f"{date:%Y-%m-%d}, {_some(days, 'day')} old")


# (first agent version, functional level). Versions are year and month, or 7.minor before 2018.
LEVELS = (
    ((5, 6), "L5"),
    ((7, 0), "L7"),
    ((7, 6), "L7_6"),
    ((7, 7), "L7_7"),
    ((7, 8), "L7_8"),
    ((7, 9), "L7_9"),
    ((7, 20), "L7_20"),
    ((7, 25), "L7_25"),
    ((7, 30), "L7_30"),
    ((7, 34), "L7_34"),
)
RELEASES = ((1808, 9), (1811, 20), (2003, 25), (2106, 30), (2206, 34))


def agent_level(version: str) -> str | None:
    """The highest functional level an agent version supports. A newer one than the table knows is L7_34."""
    match = re.match(r"^(\d+)\.(\d+)", version)
    if not match:
        return None
    major, minor = int(match[1]), int(match[2])
    if 1000 <= major <= 9999:
        minors = [level for release, level in RELEASES if major >= release]
        if not minors:
            return None
        major, minor = 7, minors[-1]
    if major == 5:
        return "L5" if minor == 6 else None
    if major != 7:
        return None
    return [level for first, level in LEVELS if first <= (major, minor)][-1]


def _rank(level: str) -> tuple[int, ...] | None:
    match = re.fullmatch(r"L(\d+)(?:_(\d+))?", level.strip(), re.IGNORECASE)
    return (int(match[1]), int(match[2] or 0)) if match else None


def functional_level(place: str) -> Judge:
    def judge(value: Any, _t: Limits) -> Verdict:
        versions, current = value["versions"], value["current"]
        if not versions:
            return Verdict("info", f"No machines in this {place}")
        levels = [level for version in versions if (level := agent_level(version))]
        best = min(levels, key=lambda level: _rank(level) or (0,), default=None)
        now = _rank(current)
        if best is None or now is None:
            return Verdict("info", "Unable to determine")
        if (_rank(best) or (0,)) > now:
            return Verdict("warning", f"Can be raised from {current} to {best}")
        return Verdict("info", f"{current} is right for these machines")

    return judge


def shutdown_after_use(value: Any, _t: Limits) -> Verdict:
    bad = value["shutdown"] and value["session_support"] == "MultiSession"
    text = "Yes" if value["shutdown"] else "No"
    return Verdict("error" if bad else "info", text + (", on a group shared by several users" if bad else ""))


def desktops_free(value: Any, _t: Limits) -> Verdict:
    if not _is_number(value) or value < 0:
        return _unexpected(value)
    return Verdict("ok" if value > 0 else "warning", f"{value:g}")


def _who_and_why(value: Any) -> str:
    who = value.get("user") or "user not known"
    return ", ".join(part for part in ("On", who, value.get("message")) if part)


def maintenance(value: Any, _t: Limits) -> Verdict:
    if not isinstance(value["on"], bool):
        return _unexpected(value["on"])
    return Verdict("warning", _who_and_why(value)) if value["on"] else Verdict("ok", "Off")


def unregistered(value: Any, _t: Limits) -> Verdict:
    count = value["count"]
    if not _is_number(count):
        return _unexpected(count)
    if count <= 0:
        return Verdict("ok", "0")
    if value["in_maintenance"]:
        return Verdict("info", f"{count:g}, and the group is in maintenance mode")
    return Verdict("warning", f"{count:g}")


def none_wanted(status: Status) -> Judge:
    """0 is good. Any other count has the given status."""

    def judge(value: Any, _t: Limits) -> Verdict:
        return (
            Verdict("ok" if value == 0 else status, f"{value:g}") if _is_number(value) else _unexpected(value)
        )

    return judge


def _maintenance_share(value: Any, t: Limits) -> tuple[Status, float]:
    count, total = value["in_maintenance"], value["total"]
    if not _is_number(count) or not _is_number(total) or count > 0 >= total:
        raise ValueError("counts do not fit together")
    share = 100 * count / total if total else 0.0
    if not count:
        return "ok", share
    return ("error" if share >= t["maintenance_error_percent"] else "warning"), share


def maintenance_percent(value: Any, t: Limits) -> Verdict:
    status, share = _maintenance_share(value, t)
    return Verdict(status, f"{share:.2f}%")


def maintenance_count(value: Any, t: Limits) -> Verdict:
    status, _ = _maintenance_share(value, t)
    return Verdict(status, f"{value['in_maintenance']:g} of {value['total']:g}")


# Failures and host connections -------------------------------------------------
def failure_reason(value: Any, _t: Limits) -> Verdict:
    if value == "None":
        return Verdict("ok", "No failed connections")
    return Verdict("warning", show(value)) if value else _unexpected(value)


def date_or(blank: str) -> Judge:
    def judge(value: Any, _t: Limits) -> Verdict:
        date = moment(value)
        if value and date is None:
            return Verdict("unknown", f"Not a date that can be read: {show(value)}")
        return Verdict("info", f"{date:%Y-%m-%d %H:%M} UTC" if date else blank)

    return judge


def hypervisor_state(value: Any, _t: Limits) -> Verdict:
    state = value["state"]
    if state == "InMaintenanceMode":
        return Verdict("warning", _who_and_why(value).replace("On,", "In maintenance mode,", 1))
    return Verdict("info" if state == "On" else "error", show(state))


def ready(value: Any, _t: Limits) -> Verdict:
    if not isinstance(value, bool):
        return _unexpected(value)
    return Verdict("info" if value else "error", show(value))


def fault_state(value: Any, _t: Limits) -> Verdict:
    return Verdict("info", "None") if value in ("", "None") else Verdict("error", show(value))


def duration(value: Any, _t: Limits) -> Verdict:
    if value == "":
        return Verdict("info", "None")
    if not _is_number(value):
        return _unexpected(value)
    minutes = int(value // 60)
    parts = ((minutes // 1440, "day"), (minutes % 1440 // 60, "hour"), (minutes % 60, "minute"))
    return Verdict("info", ", ".join(_some(count, unit) for count, unit in parts))
