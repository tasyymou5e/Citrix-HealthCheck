"""Sample data: a made-up hospital with a Citrix site, so that every page can be seen without a real one.

Every name, address and number here is invented. The same site gives the same values all day."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import psycopg

from app import demo_farm, demo_machines, demo_profiles, demo_site, demo_trends, settings
from app.context import Context
from app.demo_site import SITE_NAME, Hospital
from app.demo_trends import KINDS, History
from app.models import Pack, Site
from app.packs import monitor, output

DAY = timedelta(hours=24)
Reader = Callable[[Context, Hospital], None]


def collect(ctx: Context, pack: Pack) -> None:
    """Reports every check of the pack, in the shapes the real pack uses."""
    ctx.check_cancelled()
    READERS[pack.id](ctx, Hospital(ctx.site))


def seed_trends(conn: psycopg.Connection[Any], site: Site, hash_key: bytes, days: int = 30) -> None:
    """Writes the history of a new sample site and summarises it by hour."""
    demo_trends.seed(conn, site, hash_key, days)


def _recent(ctx: Context, h: Hospital, source: str) -> list[dict[str, Any]]:
    """The records of the last finished quarters of an hour, kept for the trends too."""
    end = demo_trends.last_step(demo_site.now())
    records = History(h).between(source, end - DAY, end)
    for record in records:
        ctx.record(KINDS[source], record)
    return records


def _latest(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in records if r["at"] == records[-1]["at"]]


# Trend packs -----------------------------------------------------------------
def _network(ctx: Context, h: Hospital) -> None:
    monitor._sessions(ctx, _recent(ctx, h, "latency"))
    reasons: dict[str, int] = {}
    for failure in _recent(ctx, h, "failures"):
        reasons[failure["reason"]] = reasons.get(failure["reason"], 0) + 1
    for reason, count in (reasons or {"All connections": 0}).items():
        ctx.observe("NET-08", reason, count)
    _recent(ctx, h, "logons")
    ctx.observe("NET-09", monitor.THIS_RUN, {"collected": 3, "expected": 3})
    for probe in _latest(_recent(ctx, h, "probes")):
        entity = f"{probe['source']} to {probe['target']}"
        kind = {"ping": True} if probe["target"].endswith("(ping)") else {}
        ctx.observe("NET-06", entity, {"p50_ms": probe["p50_ms"], "p95_ms": probe["p95_ms"]} | kind)
        ctx.observe("NET-07", entity, {"attempts": probe["attempts"], "failures": probe["failures"]} | kind)
    ctx.na("NET-10", "NetScaler", monitor.MANUAL)


def _logons(ctx: Context, h: Hospital) -> None:
    records = _recent(ctx, h, "logons")
    if not records:
        ctx.na(
            [c.id for c in monitor.LOGONS], monitor.ALL_LOGONS, "There were no logons in the last 24 hours"
        )
        return
    monitor._totals(ctx, [(r, r["total_ms"]) for r in records])
    monitor._phases(ctx, records)


def _hosts(ctx: Context, h: Hospital) -> None:
    for sample in _latest(_recent(ctx, h, "hosts")):
        host, m = sample["host"], sample["metrics"]
        ctx.observe("HST-01", host, {"read_ms": m["disk_read_ms"], "write_ms": m["disk_write_ms"]})
        for name, check in monitor.PROCESS_CHECKS.items():
            value = {
                "count": int(m.get(f"{name}_count", 1)),
                "cpu_percent": m[f"{name}_cpu"],
                "memory_mb": m[f"{name}_memory_mb"],
            }
            ctx.observe(check, host, value)
        ctx.observe("HST-06", host, m["cpu_percent"])
        ctx.observe("HST-07", host, m["memory_percent"])
        ctx.observe("HST-08", host, m["disk_queue"])


# The app's own reports and messages --------------------------------------------
def _output(ctx: Context, h: Hospital) -> None:
    values = {
        "OUT-04": [str(p) for p in ctx.site.get("exclusions") or []],
        "OUT-06": f"Citrix health check for Site {SITE_NAME} v1.0",
        "OUT-08": {
            "enabled": True,
            "host": "sample-siem01.sample.example",
            "port": 514,
            "protocol": "udp",
            "last": {"at": h.ago(1), "sent": True, "reason": None},
        },
        "OUT-09": {
            "enabled": True,
            "host": "sample-mail01.sample.example",
            "sender": True,
            "tls": "starttls",
            "recipients": 2,
            "password": "not_used",
            "last": {"at": h.ago(1), "sent": True, "reason": None},
        },
        "OUT-10": {"sites": 1, "scheduled": 1},
        "OUT-11": ctx.threshold(output.RETRIES, output.RETRIES_DEFAULT),
    }
    for check, value in values.items():
        ctx.observe(check, ctx.site.name, value)
    _about_this_run(ctx)


def _about_this_run(ctx: Context) -> None:
    """Read from the stored results, as for a real site, so that a sample report agrees with itself."""
    left = ["OUT-01", "OUT-02", "OUT-05", "OUT-07"]
    try:
        with output.connect() as conn:
            while left:
                ctx.observe(left[0], ctx.site.name, output.READERS[left[0]](ctx, conn))
                left.pop(0)
    except output.Unread as err:
        ctx.failed(left, ctx.site.name, str(err))
    except (psycopg.Error, OSError, settings.ConfigurationError) as err:
        reason = f"The app could not read its own database ({type(err).__name__})"
        ctx.failed(left, ctx.site.name, reason)


READERS: dict[str, Reader] = {
    "site": demo_farm.site,
    "controllers": demo_farm.controllers,
    "connectors": demo_farm.connectors,
    "storefront": demo_farm.storefront,
    "licensing": demo_farm.licensing,
    "catalogs": demo_farm.catalogs,
    "groups": demo_farm.groups,
    "failures": demo_farm.failures,
    "hypervisors": demo_farm.hypervisors,
    "vda-single": demo_machines.vda_single,
    "vda-multi": demo_machines.vda_multi,
    "stuck": demo_machines.stuck,
    "protocol": demo_machines.protocol,
    "pvs-farm": demo_farm.pvs_farm,
    "pvs-servers": demo_farm.pvs_servers,
    "pvs-vdisks": demo_farm.pvs_vdisks,
    "pvs-targets": demo_farm.pvs_targets,
    "profiles": demo_profiles.collect,
    "network": _network,
    "logons": _logons,
    "hosts": _hosts,
    "output": _output,
}
