"""Machines and sessions: single-session and multi-session VDAs, stuck sessions, session protocol details."""

from __future__ import annotations

from functools import partial

from app.models import Check, Pack
from app.packs.cloud import inventory as cloud_inventory
from app.packs.machines_farm import collect
from app.packs.machines_rules import IDS, MACHINE_CHECKS
from app.packs.machines_sessions import (
    PROTOCOL_CHECKS,
    PROTOCOL_IDS,
    STUCK_CHECKS,
    STUCK_IDS,
    collect_protocol,
    collect_stuck,
)

CHECKS: list[Check] = [*MACHINE_CHECKS, *STUCK_CHECKS, *PROTOCOL_CHECKS]

PACKS: list[Pack] = [
    Pack(
        "vda-single",
        "Single-session machines",
        "Virtual desktops with one user each: state in Citrix, load, write cache, services and licences.",
        tuple(IDS["single"].values()),
        partial(collect, family="single"),
        collect_cloud=partial(collect, family="single", load=cloud_inventory),
    ),
    Pack(
        "vda-multi",
        "Multi-session machines",
        "Shared desktop and app servers: state in Citrix, load, disks, RDS licensing, services and licences.",
        tuple(IDS["multi"].values()),
        partial(collect, family="multi"),
        collect_cloud=partial(collect, family="multi", load=cloud_inventory),
    ),
    Pack(
        "stuck",
        "Stuck sessions",
        "Sessions that hang at sign-in or stay open for too long.",
        STUCK_IDS,
        collect_stuck,
        collect_cloud=partial(collect_stuck, load=cloud_inventory),
    ),
    Pack(
        "protocol",
        "Session protocol details",
        "Transport, encryption and network figures of each connected HDX session.",
        PROTOCOL_IDS,
        collect_protocol,
        collect_cloud=partial(collect_protocol, load=cloud_inventory),
    ),
]
