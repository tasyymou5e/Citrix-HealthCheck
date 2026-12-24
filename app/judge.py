"""Small judges shared by the packs. Each returns a function (value, thresholds) -> Verdict."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from app.models import Judge, Verdict


def show(value: Any) -> str:
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, float):
        return f"{value:g}"
    if isinstance(value, list):
        return ", ".join(show(v) for v in value) or "None"
    if isinstance(value, dict):
        return "; ".join(f"{k}: {show(v)}" for k, v in value.items())
    return "None" if value is None else str(value)


def info(text: Callable[[Any], str] = show) -> Judge:
    return lambda value, _t: Verdict("info", text(value))


def equals(*good: Any, otherwise: str = "error") -> Judge:
    """ok when the value is one of `good` (text compared without case)."""
    wanted = {g.casefold() if isinstance(g, str) else g for g in good}

    def judge(value: Any, _t: dict[str, Any]) -> Verdict:
        found = value.casefold() if isinstance(value, str) else value
        return Verdict("ok" if found in wanted else otherwise, show(value))  # type: ignore[arg-type]

    return judge


def one_of(states: dict[Any, str], otherwise: str = "unknown") -> Judge:
    def judge(value: Any, _t: dict[str, Any]) -> Verdict:
        return Verdict(states.get(value, otherwise), show(value))  # type: ignore[arg-type]

    return judge


def _number(value: Any) -> float | None:
    return None if isinstance(value, bool) or not isinstance(value, (int, float)) else float(value)


def high(warn: str, warn_at: float, error: str, error_at: float, unit: str = "") -> Judge:
    """Higher is worse: at or above a limit counts. Limit names are editable thresholds."""

    def judge(value: Any, t: dict[str, Any]) -> Verdict:
        n = _number(value)
        if n is None:
            return Verdict("unknown", f"Not a number: {show(value)}")
        text = f"{n:g}{unit}"
        if n >= float(t.get(error, error_at)):
            return Verdict("error", text)
        return Verdict("warning" if n >= float(t.get(warn, warn_at)) else "ok", text)

    return judge


def low(warn: str, warn_below: float, error: str, error_below: float, unit: str = "") -> Judge:
    """Lower is worse: below a limit counts."""

    def judge(value: Any, t: dict[str, Any]) -> Verdict:
        n = _number(value)
        if n is None:
            return Verdict("unknown", f"Not a number: {show(value)}")
        text = f"{n:g}{unit}"
        if n < float(t.get(error, error_below)):
            return Verdict("error", text)
        return Verdict("warning" if n < float(t.get(warn, warn_below)) else "ok", text)

    return judge


def all_running(value: Any, _t: dict[str, Any]) -> Verdict:
    """value: {service name: state}. Anything not Running is an error and is named."""
    if not isinstance(value, dict) or not value:
        return Verdict("unknown", "No services were returned")
    stopped = [name for name, state in value.items() if str(state).casefold() != "running"]
    return Verdict("error", "Not running: " + ", ".join(stopped)) if stopped else Verdict("ok", "Running")


def threshold_names(checks: Iterable[Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for check in checks:
        merged.update(check.thresholds)
    return merged
