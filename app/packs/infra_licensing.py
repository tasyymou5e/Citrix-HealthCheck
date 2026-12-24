"""Pack `licensing`: the classic licence pools, the licence inventory and the activation service (LAS)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.context import Context
from app.models import RemoteError
from app.packs import infra_farm as farm
from app.packs.infra_checks import ids
from app.packs.infra_rules import EDITIONS
from app.packs.server_facts import NO_VALUE

Row = dict[str, Any]
PORT = 8083
SECONDS = 120
CLASSIC = ("LIC-03", "LIC-04", "LIC-05", "LIC-06")
INVENTORY = (
    "LIC-07",
    "LIC-08",
    "LIC-09",
    "LIC-10",
    "LIC-11",
    "LIC-12",
    "LIC-13",
    "LIC-14",
    "LIC-15",
    "LIC-26",
)
ALERTS = ("LIC-24", "LIC-25")
LAS_LICENCE = ("LIC-16", "LIC-17", "LIC-18")
CONTROLLER_SIDE = ("LIC-21", "LIC-22", "LIC-23")
NO_SERVER = "No licence server is entered in the site settings"
NOT_LAS = "This site does not use the License Activation Service"
NO_CLASSIC = "This licence server has no classic licence pools"
ONLY_CLASSIC = "This licence server uses classic licence pools, which have their own checks"


@dataclass
class Inventory:
    rows: list[Row] = field(default_factory=list)
    problem: str = ""
    answers: bool | None = None  # whether the licensing service gave its certificate; None when not tried
    las_problem: str = ""


@dataclass
class Las:
    used: bool = False
    status: str = ""
    activation: str = ""
    expiry: str = ""
    problem: RemoteError | None = None


def _pools(ctx: Context, server: str) -> tuple[list[Row], RemoteError | None]:
    """The classic pools, [] when there are none, and the reason when they could not be read."""
    try:
        rows = ctx.ps.run(server, "infra_licensing", {"read": "pools"}, timeout=SECONDS)
    except RemoteError as err:
        return [], err
    head = next((r for r in rows if r.get("key") == "pools"), {"error": NO_VALUE})
    if "error" in head:
        return [], None if head.get("absent") else RemoteError("script", head["error"])
    return [r for r in rows if r.get("row") == "pool"], None


def _ask(ctx: Context, host: str, server: str) -> Inventory:
    params = {"read": "inventory", "address": f"https://{server}:{PORT}"}
    rows = ctx.ps.run(host, "infra_licensing", params, timeout=SECONDS)
    found = {r["key"]: r for r in rows if "key" in r}
    result = Inventory([r for r in rows if r.get("row") == "license"])
    certificate = found.get("certificate", {"error": NO_VALUE})
    result.answers = "error" not in certificate
    result.problem = certificate.get("error") or found.get("inventory", {}).get("error", "")
    result.las_problem = found.get("las_inventory", {}).get("error", "")
    if not result.rows:
        result.problem = result.problem or result.las_problem
    return result


def _inventory(ctx: Context, server: str) -> Inventory:
    """Ask on the licence server itself; if that gives nothing, ask from a controller."""
    try:
        first = _ask(ctx, server, server)
        if not first.problem:
            return first
    except RemoteError as err:
        first = Inventory(problem=str(err))
        if err.kind == "auth":
            return first
    try:
        second = _ask(ctx, farm.working_controller(ctx), server)
    except RemoteError as err:
        second = Inventory(problem=str(err))
    if not second.problem:
        if not any(row.get("source") == "las" for row in second.rows):
            # An older snap-in cannot read the activation service, so what the first answer said still counts.
            second.las_problem = second.las_problem or first.las_problem
        if second.rows or not second.las_problem:
            return second
        second.problem = "It lists no licences"
    tried = [answer for answer in (first.answers, second.answers) if answer is not None]
    problem = (
        f"The licences could not be read. On the licence server: {first.problem}. "
        f"From the controller: {second.problem}. Install the Citrix licensing PowerShell snap-in on the licence "
        "server, or make the account a licence server administrator"
    )
    return Inventory([], problem, any(tried) if tried else None, first.las_problem or second.las_problem)


def _las(ctx: Context) -> Las:
    try:
        rows = farm.controllers(ctx)
    except RemoteError as err:
        return Las(problem=err)
    active = [r for r in rows if r.get("State") == "Active"]
    row = (active or rows or [{}])[0]
    status, activation, expiry = (
        str(row.get(key) or "")
        for key in ("LasConnectionStatus", "LasActivationStatus", "LasActivationExpiry")
    )
    # A controller of a site with classic licences may also say "NotConnected", so that alone proves nothing.
    used = status.casefold() == "ok" or activation.casefold() == "activated" or bool(expiry)
    return Las(used, status, activation, expiry)


# Reporting ------------------------------------------------------------------------------------------------
def _whole(*values: Any) -> bool:
    return all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values)


def _report_pool(ctx: Context, entity: str, server: str, quantity: float, used: float) -> None:
    ctx.observe("LIC-03", entity, server)
    ctx.observe("LIC-04", entity, quantity)
    ctx.observe("LIC-05", entity, {"in_use": used, "quantity": quantity})
    ctx.observe("LIC-06", entity, {"available": quantity - used, "quantity": quantity})


def _report_pools(ctx: Context, server: str, pools: list[Row]) -> None:
    for name, pool in farm.named(pools, "product"):
        entity = f"{server}|{name}"
        count, used, extra = pool.get("count"), pool.get("in_use"), pool.get("overdraft")
        if not _whole(count, used, extra):
            ctx.observe("LIC-03", entity, server)
            ctx.failed(CLASSIC[1:], entity, "The licence server did not give the counts of this pool")
            continue
        own = count - extra
        _report_pool(ctx, entity, server, own, min(used, own))
        if extra > 0:
            _report_pool(ctx, f"{entity}|overdraft", server, extra, max(0, used - own))


def _report_license(ctx: Context, entity: str, server: str, row: Row) -> None:
    ctx.observe("LIC-07", entity, server)
    ctx.observe("LIC-08", entity, row.get("product") or None)
    ctx.observe("LIC-09", entity, row.get("edition") or "")
    ctx.observe("LIC-10", entity, row.get("type") or "")
    free, used = row.get("available"), row.get("in_use")
    if _whole(free, used):
        # The activation service lists what is left. The older inventory lists the whole quantity.
        quantity = free + used if row.get("source") == "las" else free
        ctx.observe("LIC-11", entity, {"quantity": quantity, "source": row["source"]})
        ctx.observe("LIC-12", entity, {"in_use": used, "quantity": quantity, "source": row["source"]})
        ctx.observe("LIC-13", entity, {"available": quantity - used, "quantity": quantity})
        if row["source"] == "las":
            ctx.observe("LIC-26", entity, quantity)
        else:
            ctx.na("LIC-26", entity, "Only applies to licences of the activation service")
    else:
        ctx.failed(
            ("LIC-11", "LIC-12", "LIC-13", "LIC-26"), entity, "The licence server did not give the counts"
        )
    ctx.observe("LIC-14", entity, row.get("expires") or "")
    ctx.observe("LIC-15", entity, row.get("support_until") or "")


def _report_inventory(ctx: Context, server: str, found: Inventory, may_use_las: bool) -> None:
    if found.problem:
        ctx.failed(INVENTORY + ALERTS, server, found.problem)
        return
    if not found.rows:
        ctx.na(INVENTORY + ALERTS, server, "The licence server lists no licences")
        return
    dates = {}
    for name, row in farm.named(found.rows, "product", "edition", "type"):
        _report_license(ctx, f"{server}|{name}", server, row)
        dates[name] = row.get("expires") or ""
    if may_use_las and found.las_problem:
        # The licences that count are missing from the list, so it cannot show that none has expired.
        ctx.failed(ALERTS, server, f"The activation service licences could not be read: {found.las_problem}")
        return
    for check in ALERTS:
        ctx.observe(check, server, dates)


def _report_site(ctx: Context, server: str) -> None:
    """The support date the version needs, and the grace period."""
    try:
        site = farm.site(ctx)
    except RemoteError as err:
        ctx.failed("LIC-02", ctx.site.name, err)
        ctx.failed(("LIC-19", "LIC-20"), server, err)
        return
    ctx.observe("LIC-02", ctx.site.name, needed_support_date(site))
    ctx.observe("LIC-19", server, bool(site.get("LicensingGracePeriodActive")))
    hours = site.get("LicensingGraceHoursLeft")
    ctx.observe("LIC-20", server, "n/a" if hours in (None, "") else hours)


def needed_support_date(site: Row) -> str:
    """The minimum support date: a full date, or from text such as "2025.0615"."""
    if site.get("LicensingBurnInDate"):
        return str(site["LicensingBurnInDate"])
    text = str(site.get("LicensingBurnIn") or "")
    parts = re.fullmatch(r"(\d{4})\.(\d{2})(\d{2})", text)
    return f"{parts[1]}-{parts[2]}-{parts[3]}T00:00:00+00:00" if parts else text


def _report_las(ctx: Context, server: str, las: Las, found: Inventory) -> None:
    if las.problem:
        ctx.failed(CONTROLLER_SIDE, server, las.problem)
    else:
        value = {"uses_las": las.used, "status": las.status, "server_answers": found.answers}
        ctx.observe("LIC-21", server, value)
        if las.used:
            ctx.observe("LIC-22", server, las.activation)
            ctx.observe("LIC-23", server, las.expiry)
        else:
            ctx.na(("LIC-22", "LIC-23"), server, NOT_LAS)
    if las.used:
        _report_las_licence(ctx, server, found)
    elif las.problem:
        ctx.failed(LAS_LICENCE, server, las.problem)
    else:
        ctx.na(LAS_LICENCE, server, NOT_LAS)


def _report_las_licence(ctx: Context, server: str, found: Inventory) -> None:
    first = next((r for r in found.rows if r.get("source") == "las"), None)
    if first is None:
        reason = (
            found.las_problem or found.problem or "The licence server lists no activation service licences"
        )
        ctx.failed("LIC-18", server, reason)
    else:
        ctx.observe("LIC-18", server, first.get("support_until") or "")
    try:
        site = farm.site(ctx)
    except RemoteError as err:
        ctx.failed(("LIC-16", "LIC-17"), server, err)
        return
    edition = str(site.get("LicenseEdition") or "")
    ctx.observe(
        "LIC-16",
        server,
        {
            "product": f"LAS/CCS {site.get('LicenseModel') or ''}".strip(),
            "edition": EDITIONS.get(edition, edition),
            "type": "LAS",
            "quantity": "Unlimited",
        },
    )
    farm.observe(ctx, "LIC-17", server, site, "LicensedSessionsActive")


def collect_licensing(ctx: Context) -> None:
    server = ctx.site.get("license_server").strip()
    if not server:
        ctx.na(ids("LIC"), ctx.site.name, NO_SERVER)
        return
    ctx.progress(f"Reading licences from {server}")
    pools, pool_problem = _pools(ctx, server)
    las = _las(ctx)
    if pool_problem and pool_problem.kind == "auth":
        found = Inventory(problem=str(pool_problem))  # a second refused sign-in could lock the account
    else:
        found = _inventory(ctx, server) if not pools or las.status else Inventory()
    listed = any(r.get("source") == "las" for r in found.rows)
    # A status, with no sign of another kind of licence, means the activation service is in use but not well.
    las.used = las.used or listed or bool(las.status and not pools and not found.rows)
    if pools and not listed and not las.used:
        found = Inventory(answers=found.answers)

    ways = ["Classic licence data"] if pools else []
    ways += ["Licensing service"] if found.answers else []
    if ways:
        ctx.observe("LIC-01", server, ways)
    else:
        ctx.failed(
            "LIC-01", server, found.problem or str(pool_problem or "The licence server did not answer")
        )

    if pool_problem:
        ctx.failed(CLASSIC, server, pool_problem)
    elif not pools:
        ctx.na(CLASSIC, server, NO_CLASSIC)
    else:
        _report_pools(ctx, server, pools)
    if pools and not found.rows and not found.problem:
        ctx.na(INVENTORY + ALERTS, server, ONLY_CLASSIC)
    else:
        _report_inventory(ctx, server, found, las.used or las.problem is not None)
    _report_site(ctx, server)
    _report_las(ctx, server, las, found)
