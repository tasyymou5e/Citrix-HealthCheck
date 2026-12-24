"""Collects the checks and packs from app/packs/*. Each pack module exports CHECKS and PACKS."""

from __future__ import annotations

import importlib
from functools import cache
from typing import Any

from app.models import Check, Observation, Pack, Site, Verdict

MODULES = ("infrastructure", "machines", "pvs", "profiles", "monitor", "output")


@cache
def _load() -> tuple[dict[str, Check], dict[str, Pack]]:
    checks: dict[str, Check] = {}
    packs: dict[str, Pack] = {}
    for name in MODULES:
        module = importlib.import_module(f"app.packs.{name}")
        for check in module.CHECKS:
            if check.id in checks:
                raise ValueError(f"Check {check.id} is defined twice")
            checks[check.id] = check
        for pack in module.PACKS:
            if pack.id in packs:
                raise ValueError(f"Pack {pack.id} is defined twice")
            packs[pack.id] = pack
    return checks, packs


def checks() -> dict[str, Check]:
    return _load()[0]


def all_packs() -> dict[str, Pack]:
    return _load()[1]


def _fits(check: Check, site: Site) -> bool:
    kind = "onprem" if site.kind == "demo" else site.kind
    if check.needs_pvs and not site.get("pvs_servers") and site.kind != "demo":
        return False
    return kind in check.kinds


def packs_for(site: Site) -> list[Pack]:
    """Packs with at least one check that fits this site."""
    known = checks()
    return [p for p in all_packs().values() if any(_fits(known[c], site) for c in p.checks)]


def checks_for(pack: Pack, site: Site) -> list[Check]:
    known = checks()
    return [known[c] for c in pack.checks if _fits(known[c], site)]


def evaluate(obs: Observation, thresholds: dict[str, Any]) -> Verdict:
    """The only place a value becomes a status. An unread value is always unknown."""
    if obs.read == "failed":
        return Verdict("unknown", obs.reason or "Could not be read")
    if obs.read == "not_applicable":
        return Verdict("not_applicable", obs.reason or "Does not apply")
    check = checks()[obs.check]
    try:
        return check.judge(obs.value, {**check.thresholds, **thresholds})
    except (TypeError, ValueError, KeyError, AttributeError, IndexError) as err:
        return Verdict("unknown", f"Unexpected value ({type(err).__name__})")
