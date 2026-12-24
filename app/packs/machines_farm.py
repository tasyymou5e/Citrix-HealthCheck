"""Collects the vda-single and vda-multi packs: what Citrix knows, then each machine itself."""

from __future__ import annotations

from itertools import batched
from typing import Any

from app.context import Context
from app.models import RemoteError
from app.packs import machines_probe
from app.packs.machines_hosts import CHUNK, Options, Report, collect_hosts
from app.packs.machines_inventory import ALL_MACHINES, Inventory, Loader, Row, as_list, hours_since, inventory
from app.packs.machines_rules import IDS

KIND = {"single": "single-session", "multi": "multi-session"}
# Fact key: (field, what to call it). Text that Citrix holds as null is sent as "".
TEXT_FIELDS = {
    "catalog": "catalog",
    "group": "delivery_group",
    "power": "power_state",
    "hosted_on": "hosted_on",
}
LIST_FIELDS = {"users": "users", "tags": "tags"}


def in_family(machine: Row, family: str) -> bool:
    """Anything not marked multi-session counts as single-session, so that no machine is dropped."""
    multi = str(machine.get("session_support")).casefold() == "multisession"
    return multi == (family == "multi")


def collect(ctx: Context, family: str, load: Loader = inventory) -> None:
    checks = tuple(IDS[family].values())
    try:
        inv = load(ctx)
        inv.require("machines")
    except RemoteError as err:
        ctx.failed(checks, ALL_MACHINES, err)
        return
    machines = [m for m in inv.machines if in_family(m, family)]
    if not machines:
        ctx.na(checks, ALL_MACHINES, f"The site has no {KIND[family]} machines")
        return
    options = Options.read(ctx, family)
    for machine in machines:
        _citrix_facts(Report(ctx, options, machine["entity"]), machine, inv)
    _addresses(ctx, machines, options)
    collect_hosts(ctx, machines, options, inv)


def _missing(machine: Row, *names: str) -> str:
    absent = [name for name in names if name not in machine]
    return f"Citrix did not return {', '.join(absent)}" if absent else ""


def _off(machine: Row) -> bool:
    return str(machine.get("power_state")).casefold() == "off"


def _text(machine: Row, name: str) -> str:
    return str(machine.get(name) or "")


def _citrix_facts(report: Report, machine: Row, inv: Inventory) -> None:
    def give(key: str, names: tuple[str, ...], value: Any) -> None:
        if reason := _missing(machine, *names):
            report.failed(key, reason)
        else:
            report.ok(key, value() if callable(value) else value)

    give("name", ("dns_name",), _text(machine, "dns_name"))
    for key, name in TEXT_FIELDS.items():
        give(key, (name,), _text(machine, name))
    for key, name in LIST_FIELDS.items():
        give(key, (name,), as_list(machine.get(name)))
    power = _text(machine, "power_state")
    registration = _text(machine, "registration_state")
    state = ("registration_state", "power_state")
    give("registration", state, {"registration": registration, "power": power})
    version = {"version": _text(machine, "agent_version"), "registration": registration, "power": power}
    give("vda_version", ("agent_version", *state), version)
    give("last_connection", ("last_connection",), lambda: _last_connection(machine))
    count = machine.get("session_count")
    users = len(as_list(machine.get("users")))
    give(
        "sessions", ("session_count", "users"), None if count is None else {"sessions": count, "users": users}
    )
    _maintenance(report, machine, inv)
    _image(report, machine, power)
    _load_index(report, machine)
    if inv.site_name:
        report.ok("site", inv.site_name)
    else:
        report.failed("site", inv.errors.get("site") or "Citrix did not return the site name")


def _last_connection(machine: Row) -> Row:
    hours = hours_since(machine["last_connection"])
    return {"last": machine["last_connection"], "days_ago": None if hours is None else round(hours / 24, 2)}


def _load_index(report: Report, machine: Row) -> None:
    if machine.get("load_index") is not None:
        report.ok("load", machine["load_index"])
    elif _off(machine):
        report.na("load", "The machine is off")
    else:
        report.failed("load", "Citrix has no load index for the machine")


def _image(report: Report, machine: Row, power: str) -> None:
    if reason := _missing(machine, "provisioning_type"):
        report.failed("image", reason)
    elif _text(machine, "provisioning_type").upper() != "MCS":
        report.na("image", "The machine is not made by MCS")
    elif machine.get("image_out_of_date") is None:
        report.failed("image", "Citrix did not say if the image is out of date")
    else:
        report.ok("image", {"out_of_date": machine["image_out_of_date"], "power": power})


def _maintenance(report: Report, machine: Row, inv: Inventory) -> None:
    on = machine.get("maintenance")
    if on is None:
        report.failed("maintenance", "Citrix did not return the maintenance mode")
        return
    user = inv.maintenance.get(_text(machine, "machine_name").casefold()) if on else None
    note = ""
    if on and not user:
        why = inv.errors.get("maintenance")
        note = f"Who set it is not known: {why}" if why else "The Citrix log does not say who set it"
    message = machine.get("maintenance_message") if on else None
    report.ok("maintenance", {"on": on, "user": user, "message": message, "note": note})


def _addresses(ctx: Context, machines: list[Row], options: Options) -> None:
    named = []
    for machine in machines:
        if machine.get("dns_name"):
            named.append(machine)
        else:
            Report(ctx, options, machine["entity"]).failed("ip", "The machine has no DNS name in Citrix")
    dns_is_down = False
    for number, chunk in enumerate(batched(named, CHUNK)):
        if dns_is_down:
            for machine in chunk:
                reason = "Not tried: the name service did not answer for the machines before this one"
                Report(ctx, options, machine["entity"]).failed("ip", reason)
            continue
        results = ctx.map(lambda m: machines_probe.resolve(m["dns_name"]), chunk)
        dns_is_down = number == 0 and all(isinstance(found, RemoteError) for _, found in results)
        for machine, found in results:
            report = Report(ctx, options, machine["entity"])
            if isinstance(found, RemoteError):
                report.failed("ip", found)
            else:
                report.ok("ip", found)
