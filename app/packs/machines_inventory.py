"""The machine, session and catalog list, read once in each run from the first controller that answers.

`parse` accepts rows from any source, so Citrix Cloud can send the same rows. Row types, by "row":
  site         name
  machine      uid, dns_name, machine_name, catalog, delivery_group, power_state, registration_state,
               maintenance, maintenance_message, hosted_on, agent_version, users, tags, image_out_of_date,
               provisioning_type, last_connection, load_index, session_count, session_support, session_user
  session      uid, session_id, dns_name, machine_name, catalog, delivery_group, user, brokering_user, state,
               app_state, state_changed, brokered, brokering_duration, establishment_duration, connection_mode,
               logon_in_progress, logoff_in_progress, client_address, protocol
  catalog      name, write_back_cache (true, false, or null when it could not be read), error
  maintenance  machine, user: who turned maintenance mode on
  error        part (site, machines, sessions, catalogs, maintenance), error
  done         last row; without it the list was cut off
Leave a field out when it could not be read. Send null when Citrix holds nothing. Times are UTC ISO text,
durations are milliseconds.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.context import Context
from app.models import RemoteError

SCRIPT = "machines_broker"
TIMEOUT = 300
CACHE_KEY = "machines:inventory"
ALL_MACHINES = "All machines"
ALL_SESSIONS = "All sessions"
Row = dict[str, Any]


@dataclass
class Inventory:
    site_name: str | None = None
    machines: list[Row] = field(default_factory=list)
    sessions: list[Row] = field(default_factory=list)
    catalogs: dict[str, Row] = field(default_factory=dict)
    maintenance: dict[str, str] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)

    def require(self, part: str) -> None:
        if part in self.errors:
            raise RemoteError("script", f"Citrix could not list the {part}: {self.errors[part]}")


Loader = Callable[[Context], Inventory]


def as_list(value: Any) -> list[Any]:
    """PowerShell may send a list of one as a single value, and an empty list as null."""
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def hours_since(text: str | None, now: datetime | None = None) -> float | None:
    if not text:
        return None
    then = datetime.fromisoformat(text)
    if then.tzinfo is None:
        then = then.replace(tzinfo=UTC)
    return ((now or datetime.now(UTC)) - then).total_seconds() / 3600


def _name_machines(machines: list[Row]) -> None:
    """Gives each machine a readable name that no other machine has."""
    seen: set[str] = set()
    for machine in machines:
        name = machine.get("dns_name") or machine.get("machine_name") or f"Machine {machine.get('uid')}"
        if name.casefold() in seen:
            name = f"{name}|{machine.get('uid')}"
        seen.add(name.casefold())
        machine["entity"] = name


def parse(rows: list[Row]) -> Inventory:
    if not any(row.get("row") == "done" for row in rows):
        raise RemoteError("protocol", "The answer from Citrix was cut off before the end")
    found = Inventory()
    for row in rows:
        match row.get("row"):
            case "site":
                found.site_name = row.get("name")
            case "machine":
                found.machines.append(dict(row))
            case "session":
                found.sessions.append(row)
            case "catalog":
                found.catalogs[row["name"]] = row
            case "maintenance":
                found.maintenance[str(row["machine"]).casefold()] = row["user"]
            case "error":
                found.errors[row["part"]] = row["error"]
    _name_machines(found.machines)
    return found


def load(ctx: Context) -> Inventory:
    controllers = ctx.site.get("controllers") or []
    if not controllers:
        raise RemoteError("unreachable", "No controller is set for this site. Add one in the site settings")
    params = {"log_days": int(ctx.threshold("vda_maintenance_log_days", 30))}
    problems = []
    for controller in controllers:
        ctx.progress(f"Reading machines and sessions from {controller}")
        try:
            return parse(ctx.ps.run(controller, SCRIPT, params, timeout=TIMEOUT))
        except RemoteError as err:
            problems.append(f"{controller}: {err}")
            if err.kind == "auth":  # Another try with the same password could lock the account.
                raise RemoteError("auth", problems[-1]) from err
    raise RemoteError("unreachable", "No controller gave the machine list. " + "; ".join(problems))


def inventory(ctx: Context) -> Inventory:
    return ctx.cached(CACHE_KEY, lambda: load(ctx))
