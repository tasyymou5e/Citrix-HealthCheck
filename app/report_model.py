"""The parts a report is made of. Both files, HTML and Word, are drawn from the same list of parts."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, tzinfo

STATUSES = ("error", "warning", "unknown", "ok", "info", "not_applicable")
STATUS_TEXT = {
    "error": "Error",
    "warning": "Warning",
    "unknown": "Unknown",
    "ok": "OK",
    "info": "Information",
    "not_applicable": "Does not apply",
}
STATUS_ICON = {"error": "✕", "warning": "▲", "unknown": "?", "ok": "✓", "info": "i", "not_applicable": "–"}
SAMPLE_TEXT = "Sample data. Nothing here was read from a real site."

# Not allowed in XML 1.0, or able to change how the surrounding text reads (direction overrides).
_BAD = re.compile(
    "[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff\ufdd0-\ufdef\ufffe\uffff]"
)
_SPACE = re.compile(r"[\t\r\n\u2028\u2029]+")


def clean(value: object) -> str:
    """Text both file formats accept. A character that is not allowed becomes a visible replacement mark."""
    return _BAD.sub("\ufffd", _SPACE.sub(" ", str(value)))


@dataclass(frozen=True)
class Mark:
    """A status, always shown as an icon with its name."""

    status: str

    @property
    def text(self) -> str:
        return STATUS_TEXT[self.status]


Cell = str | Mark


@dataclass(frozen=True)
class Heading:
    text: str
    level: int = 1


@dataclass(frozen=True)
class Text:
    text: str
    kind: str = ""  # "", "lead" or "note"


@dataclass(frozen=True)
class Tiles:
    """Single figures: (label, value, status or "")."""

    items: tuple[tuple[str, str, str], ...]


@dataclass(frozen=True)
class Table:
    caption: str
    columns: tuple[str, ...]
    rows: list[tuple[Cell, ...]]
    widths: tuple[int, ...]  # in percent
    numeric: frozenset[int] = frozenset()


@dataclass(frozen=True)
class Series:
    name: str
    values: tuple[float | None, ...]  # None was not read: the line has a gap there


@dataclass(frozen=True)
class LineChart:
    title: str
    description: str  # what the picture shows, for people who cannot see it
    times: tuple[datetime, ...]  # in the time zone to show
    series: tuple[Series, ...]
    unit: str = "ms"
    limit: tuple[str, float] | None = None


@dataclass(frozen=True)
class BarChart:
    title: str
    description: str
    labels: tuple[str, ...]
    series: tuple[Series, ...]
    unit: str = "ms"
    limit: tuple[str, float] | None = None


Part = Heading | Text | Tiles | Table | LineChart | BarChart


@dataclass(frozen=True)
class Report:
    title: str
    subtitle: str
    sample: bool
    made: str  # when the file was made
    file_name: str  # without the ending
    parts: list[Part]
    logo_png: bytes = b""
    counts: dict[str, int] = field(default_factory=dict)
    headline: str = ""


# How figures are written -------------------------------------------------------
def number(value: float) -> str:
    return f"{value:,.0f}" if abs(value) >= 100 or value == int(value) else f"{value:,.1f}"


def figure(value: float | None, unit: str = "ms") -> str:
    if value is None:
        return "Not read"
    if unit == "ms" and abs(value) >= 1000:
        return f"{value / 1000:,.1f} s"
    if unit == "%":
        return f"{value:.1f}".removesuffix(".0") + "%"
    return f"{number(value)} {unit}".strip()


def size(value: int | None) -> str:
    if value is None:
        return "Not read"
    amount, sign = float(abs(value)), "-" if value < 0 else ""
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if amount < 1024 or unit == "TB":
            return f"{sign}{amount:,.0f} {unit}" if unit in ("bytes", "KB") else f"{sign}{amount:,.1f} {unit}"
        amount /= 1024
    raise AssertionError


def plural(count: int, one: str, many: str = "") -> str:
    return f"{count:,} {one if count == 1 else many or one + 's'}"


def moment(value: datetime | str | None, zone: tzinfo, missing: str = "Not known") -> str:
    if value is None:
        return missing
    at = datetime.fromisoformat(value) if isinstance(value, str) else value
    return at.astimezone(zone).strftime("%Y-%m-%d %H:%M")


def joined(parts: Iterable[str]) -> str:
    """a, b and c"""
    some = list(parts)
    return some[0] if len(some) == 1 else f"{', '.join(some[:-1])} and {some[-1]}" if some else ""


# Scales, shared by the drawings of both files --------------------------------------
def ticks(highest: float, wanted: int = 4) -> list[float]:
    """Round numbers from 0 up to at least `highest`."""
    top = highest if highest > 0 else 1.0
    size_of = 10.0 ** len(str(int(top)))
    steps = [size_of / 10**e * m for e in range(1, 6) for m in (5, 2.5, 2, 1)]
    step = next((s for s in sorted(steps) if top / s <= wanted), size_of)
    count = int(-(-top // step))
    return [round(step * n, 6) for n in range(count + 1)]


def tick_text(value: float, unit: str, highest: float) -> str:
    if unit == "ms" and highest >= 10_000:
        return f"{value / 1000:g} s"
    return f"{value:,g}" + ("%" if unit == "%" else f" {unit}" if unit else "")


def highest(chart: LineChart | BarChart) -> float:
    values = [v for s in chart.series for v in s.values if v is not None]
    if chart.limit and values:
        values.append(chart.limit[1])
    return max(values, default=0.0)


def time_ticks(times: tuple[datetime, ...], wanted: int = 6) -> list[tuple[int, str]]:
    """(position in `times`, text)"""
    if not times:
        return []
    long = (times[-1] - times[0]).total_seconds() > 3 * 86400
    step = max(1, -(-len(times) // wanted))
    pattern = "%d %b" if long else "%d %b %H:%M"
    found: list[tuple[int, str]] = []
    for position in range(0, len(times), step):
        text = times[position].strftime(pattern)
        if not found or found[-1][1] != text:
            found.append((position, text))
    return found
