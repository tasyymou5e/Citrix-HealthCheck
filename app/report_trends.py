"""The trend parts of a report, from what app.trends.summarize() returns."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

from app.packs.monitor import HOST_METRICS
from app.report_model import (
    BarChart,
    Heading,
    LineChart,
    Part,
    Series,
    Table,
    Text,
    Tiles,
    figure,
    joined,
    moment,
    plural,
)

SOURCES = {
    "latency": "Network",
    "logons": "Logons",
    "failures": "Failed connections",
    "hosts": "Session hosts",
    "probes": "Connection probes",
}
CAUSES = {"network": "Network", "host": "Session host", "mixed": "Both", "unknown": "Not known"}
DIRECTIONS = {
    "rising": "Getting slower",
    "falling": "Getting faster",
    "steady": "Steady",
    "unknown": "Not known",
}
VERDICTS = {
    "ok": "No problem found",
    "problem": "Problem found",
    "unknown": "Not known",
    "not_enough_data": "Not enough data",
    "not_set_up": "Not set up",
}
VERDICT_STATUS = {"ok": "ok", "problem": "warning"}
CHARTED = ("cpu_percent", "memory_percent", "disk_read_ms", "disk_write_ms", "disk_queue")
FIGURES = (("Readings", "count"), ("Median", "p50"), ("P95", "p95"), ("P99", "p99"))
MOST_TIMES = 24  # rows in a table of times; longer periods show the slowest
MOST_GAPS = 20
MOST_HOSTS = 50
MOST_PROBE_CHARTS = 6
Row = dict[str, Any]


class _Trends:
    def __init__(self, found: Row, level: int) -> None:
        self.t = found
        self.level = level
        self.zone: tzinfo = ZoneInfo(found["timezone"])
        self.times: tuple[datetime, ...] = tuple(at.astimezone(self.zone) for at in found["times"])
        self.parts: list[Part] = []

    def head(self, text: str, deeper: int = 0) -> None:
        self.parts.append(Heading(text, self.level + deeper))

    def say(self, text: str | None, kind: str = "") -> None:
        if text:
            self.parts.append(Text(text, kind))

    def table(
        self, caption: str, columns: tuple[str, ...], rows: list[Any], widths: tuple[int, ...], text: int = 1
    ) -> None:
        """The first `text` columns hold text, the others figures."""
        if rows:
            self.parts.append(Table(caption, columns, rows, widths, frozenset(range(text, len(columns)))))

    def lines(
        self,
        title: str,
        series: list[tuple[str, list[float | None]]],
        unit: str = "ms",
        limit: tuple[str, float] | None = None,
    ) -> None:
        """A chart over time with its table, when there is anything to draw."""
        some = tuple(Series(name, tuple(values)) for name, values in series if _any(values))
        if not some:
            return
        highest = max(v for v in some[-1].values if v is not None)
        about = (
            f"Line chart of {joined([s.name for s in some])} from {self.when(self.times[0])} to"
            f" {self.when(self.times[-1])}. Highest {some[-1].name}: {figure(highest, unit)}."
        )
        self.parts.append(LineChart(title, about, self.times, some, unit, limit))
        self._times_table(title, some, unit)

    def _times_table(self, title: str, series: tuple[Series, ...], unit: str) -> None:
        key = series[-1].values
        filled = [i for i, v in enumerate(key) if v is not None]
        shown = sorted(sorted(filled, key=lambda i: -(key[i] or 0))[:MOST_TIMES])
        caption = f"{title}: all {plural(len(filled), 'time')} with readings"
        if len(shown) < len(filled):
            caption = (
                f"{title}: the {len(shown)} times with the highest {series[-1].name}, of {len(filled):,}"
            )
        rows = [(self.when(self.times[i]), *(figure(s.values[i], unit) for s in series)) for i in shown]
        wide = 70 // len(series)
        self.table(caption, ("Time", *(s.name for s in series)), rows, (30, *[wide] * len(series)))

    def when(self, at: datetime | None) -> str:
        return moment(at, self.zone)

    def limit(self, name: str, text: str, factor: float = 1) -> tuple[str, float] | None:
        value = self.t["limits"].get(name)
        return (text, float(value) * factor) if isinstance(value, int | float) else None

    # Sections ------------------------------------------------------------------
    def coverage(self) -> None:
        cover = self.t["coverage"]
        self.head("Coverage")
        enough = "enough" if cover["enough"] else "not enough"
        self.say(
            f"{figure(cover['percent'], '%')} of the expected collections were made. That is {enough} for a"
            f" verdict; at least {figure(cover['minimum'], '%')} is needed."
        )
        rows = []
        gaps: list[tuple[str, str, str]] = []
        for key, source in cover["sources"].items():
            title = SOURCES.get(key, key)
            if not source["set_up"]:
                rows.append((title, "Not set up", "", "", ""))
                continue
            rows.append(
                (
                    title,
                    source["last_error"] or "None",
                    figure(source["percent"], "%"),
                    f"{source['failed']:,}",
                    f"{len(source['gaps']):,}",
                )
            )
            gaps += [(title, self.when(g["start"]), self.when(g["end"])) for g in source["gaps"]]
        columns = ("Source", "Last error", "Collected", "Failed", "Gaps")
        self.table("Coverage by source", columns, rows, (22, 42, 12, 12, 12), 2)
        more = f", the first {MOST_GAPS} of {len(gaps):,}" if len(gaps) > MOST_GAPS else ""
        self.table(f"Times without data{more}", ("Source", "From", "To"), gaps[:MOST_GAPS], (40, 30, 30), 3)

    def verdict(self) -> None:
        self.head("Verdict")
        verdict = self.t["verdict"]
        self.say(verdict["text"], "lead")
        self.say(verdict["reason"])
        rows = []
        for area, title in (
            ("network", "Session response"),
            ("logons", "Logons"),
            ("hosts", "Session hosts"),
        ):
            one = self.t["findings"][area]
            text = ". ".join(p.rstrip(".") for p in (one["text"], one["reason"]) if p) + "."
            rows.append((title, VERDICTS.get(one["status"], one["status"]), text, f"{one['samples']:,}"))
        columns = ("Area", "Result", "Finding", "Readings")
        self.table("Findings by area", columns, rows, (16, 18, 52, 14), 3)

    def network(self) -> None:
        net = self.t["network"]
        self.head("Network")
        if not net["count"]:
            self.say("No session readings were collected in this period.")
        else:
            self.parts.append(
                Tiles(
                    (
                        ("Median round trip", figure(net["p50"]), ""),
                        ("P95 round trip", figure(net["p95"]), ""),
                        ("Slow readings", figure(net["slow_percent"], "%"), ""),
                        ("Direction", DIRECTIONS.get(net["direction"], net["direction"]), ""),
                    )
                )
            )
            limit = self.limit("rtt_slow_ms", "Limit")
            series = net["series"]
            self.lines(
                "ICA round trip", [("Median", series["rtt_p50"]), ("P95", series["rtt_p95"])], limit=limit
            )
            self.lines(
                "Network round trip", [("Median", series["network_p50"]), ("P95", series["network_p95"])]
            )
            self._causes(net["causes"])
            rows = [("ICA round trip", *_figures(net)), ("Network round trip", *_figures(net["latency"]))]
            self.table("Round trip in this period", _columns("Measure"), rows, (32, 17, 17, 17, 17))
        older = net["machine_average"]
        if older["count"]:
            self.say(
                "Machine average is an hourly average for each machine from before collection began.", "note"
            )
            self.lines("Machine average", [("Machine average", older["series"])])

    def _causes(self, causes: dict[str, int]) -> None:
        if not sum(causes.values()):
            return
        items = [(CAUSES.get(name, name), count) for name, count in causes.items()]
        self.parts.append(
            BarChart(
                "Slow readings by cause",
                "Bar chart: " + ", ".join(f"{name} {count:,}" for name, count in items) + ".",
                tuple(name for name, _ in items),
                (Series("Slow readings", tuple(float(count) for _, count in items)),),
                "",
            )
        )
        self.table(
            "Slow readings by cause", ("Cause", "Readings"), [(n, f"{c:,}") for n, c in items], (60, 40)
        )

    def logons(self) -> None:
        log = self.t["logons"]
        self.head("Logons")
        if not log["count"]:
            self.say("No logons were collected in this period.")
            return
        self.parts.append(
            Tiles(
                (
                    ("Logons", f"{log['count']:,}", ""),
                    ("Median logon", figure(log["p50"]), ""),
                    ("P95 logon", figure(log["p95"]), ""),
                    ("Slow logons", figure(log["slow_percent"], "%"), ""),
                    ("Direction", DIRECTIONS.get(log["direction"], log["direction"]), ""),
                )
            )
        )
        limit = self.limit("logon_slow_seconds", "Limit", 1000)
        self.lines(
            "Logon duration",
            [("Median", log["series"]["p50"]), ("P95", log["series"]["p95"])],
            limit=limit,
        )
        slowest = self.t["slowest_phase"]
        if slowest:
            self.say(
                f"The slowest phase is {slowest['title']}, with a P95 of {figure(slowest['p95'])}. Phases can"
                " overlap, so they do not add up to the logon time."
            )
        self._spread("Logon phases", "Phase", log["phases"], "title")
        self._spread("Logons by shift window", "Window", self.t["shift_windows"], "window", limit)
        note = self.t["by_user_note"]
        people = [
            (u["user"], f"{u['count']:,}", figure(u["p50"]), figure(u["p95"])) for u in self.t["by_user"]
        ]
        self.table(
            "Slowest users, shown as codes",
            ("User code", "Logons", "Median", "P95"),
            people,
            (40, 20, 20, 20),
        )
        self.say(note, "note")

    def _spread(
        self, title: str, column: str, rows: list[Row], name: str, limit: tuple[str, float] | None = None
    ) -> None:
        read = [r for r in rows if r["count"]]
        if read:
            series = (
                Series("Median", tuple(r["p50"] for r in read)),
                Series("P95", tuple(r["p95"] for r in read)),
            )
            about = "; ".join(f"{r[name]}: median {figure(r['p50'])}, P95 {figure(r['p95'])}" for r in read)
            labels = tuple(str(r[name]) for r in read)
            self.parts.append(BarChart(title, f"Bar chart. {about}.", labels, series, "ms", limit))
        table = [(str(r[name]), *(_figures(r) if r["count"] else ("0", *["Not read"] * 3))) for r in rows]
        self.table(title, _columns(column, "Logons"), table, (32, 17, 17, 17, 17))

    def hosts(self) -> None:
        hosts = self.t["hosts"]
        self.head("Session hosts")
        if not hosts["metrics"]:
            self.say("No session host readings were collected in this period.")
            return
        for name, found in hosts["metrics"].items():
            title, unit = metric(name)
            if name in CHARTED:
                limit = self.limit("disk_latency_ms", "Limit") if unit == "ms" else None
                series = [("Median", found["series"]["p50"]), ("P95", found["series"]["p95"])]
                self.lines(title, series, unit, limit)
        rows = []
        for name, found in hosts["metrics"].items():
            title, unit = metric(name)
            rows.append((title, *_figures(found, unit)))
        self.table("All hosts together", _columns("Measure"), rows, (32, 17, 17, 17, 17))
        shown = hosts["by_host"][:MOST_HOSTS]
        rows = []
        for one in shown:
            for name, found in one["metrics"].items():
                title, unit = metric(name)
                rows.append((one["host"], title, *_figures(found, unit)[:3]))
        more = f", the {len(shown)} with the slowest disks, of {len(hosts['by_host']):,}"
        caption = "By host" + (more if len(shown) < len(hosts["by_host"]) else "")
        columns = ("Host", "Measure", "Readings", "Median", "P95")
        self.table(caption, columns, rows, (30, 28, 14, 14, 14), 2)

    def probes(self) -> None:
        probes = self.t["probes"]
        self.head("Connection probes")
        if not probes:
            self.say("No connection probes ran in this period.")
            return
        if any(p["target"].endswith("(ping)") for p in probes):
            self.say("A firewall may block ping, so a ping without a reply does not prove a fault.", "note")
        for one in probes[:MOST_PROBE_CHARTS]:
            title = f"{one['source']} to {one['target']}"
            self.lines(title, [("Median", one["series"]["p50"]), ("P95", one["series"]["p95"])])
        if len(probes) > MOST_PROBE_CHARTS:
            self.say(f"Charts are shown for the first {MOST_PROBE_CHARTS} of {len(probes):,} probes.", "note")
        rows = [
            (
                p["source"],
                p["target"],
                f"{p['attempts']:,}",
                f"{p['failures']:,} ({figure(p['failure_percent'], '%')})" if p["attempts"] else "Not tried",
                figure(p["p50"]),
                figure(p["p95"]),
            )
            for p in probes
        ]
        columns = ("From", "To", "Attempts", "Failed", "Median", "P95")
        self.table("All probes", columns, rows, (22, 26, 12, 16, 12, 12), 2)

    def failures(self) -> None:
        found = self.t["failures"]
        self.head("Failed connections")
        if not self.t["coverage"]["sources"]["failures"]["percent"]:
            self.say("Failed connections were not read in this period, so their number is not known.")
            return
        self.say(f"{plural(found['count'], 'connection')} failed in this period.")
        rows = [(r["reason"], f"{r['count']:,}") for r in found["by_reason"]]
        self.table("Failed connections by reason", ("Reason", "Connections"), rows, (70, 30))

    def worst(self) -> None:
        self.head("Worst places")
        places = (("by_subnet", "Client subnet"), ("by_machine", "Machine"), ("by_group", "Delivery group"))
        for key, title in places:
            rows = [
                (
                    p["name"],
                    f"{p['count']:,}",
                    figure(p["p50"]),
                    figure(p["p95"]),
                    figure(p["slow_percent"], "%"),
                )
                for p in self.t[key]
            ]
            columns = (title, "Readings", "Median", "P95", "Slow")
            self.table(f"Round trip by {title.lower()}", columns, rows, (36, 16, 16, 16, 16))
        if not any(self.t[key] for key, _ in places):
            self.say("There are no readings to compare places with.")
        elif any(p["count"] < 10 for key, _ in places for p in self.t[key]):
            self.say("Places with fewer than 10 readings come last. Their figures say little.", "note")

    def comparison(self) -> None:
        old = self.t["comparison"]
        if not old:
            return
        self.head("Compared with the period before")
        self.say(
            f"The period before ran from {self.when(old['start'])} to {self.when(old['end'])}."
            f" Coverage of network readings: {figure(old['coverage_percent'], '%')}."
        )
        rows = []
        for area, title, change in (
            ("network", "ICA round trip", "rtt_p95"),
            ("logons", "Logon duration", "logon_p95"),
        ):
            now, then = self.t[area], old[area]
            for key, name in (("p50", "median"), ("p95", "P95")):
                percent = old["change"][change] if key == "p95" else _percent(then[key], now[key])
                changed = _change(percent)
                rows.append((f"{title}, {name}", figure(then[key]), figure(now[key]), changed))
            slow = (figure(then["slow_percent"], "%"), figure(now["slow_percent"], "%"))
            rows.append((f"{title}, slow", *slow, _points(then["slow_percent"], now["slow_percent"])))
        columns = ("Measure", "Before", "This period", "Change")
        self.table("Compared with the period before", columns, rows, (34, 18, 18, 30))
        for area, title, key in (
            ("network", "ICA round trip", "rtt_p95"),
            ("logons", "Logon duration", "p95"),
        ):
            if not _any(old[area]["series"][key]):
                self.say(f"{title}: the period before has no readings, so there is no chart of both periods.")
                continue
            series = [("P95 before", old[area]["series"][key]), ("P95", self.t[area]["series"][key])]
            self.lines(f"{title}, both periods", series)


def _any(values: list[float | None]) -> bool:
    return any(v is not None for v in values)


def _columns(first: str, count: str = "Readings") -> tuple[str, ...]:
    return (first, count, *(title for title, key in FIGURES if key != "count"))


def _figures(found: Row, unit: str = "ms") -> tuple[str, str, str, str]:
    return (f"{found['count']:,}", *(figure(found[k], unit) for k in ("p50", "p95", "p99")))  # type: ignore[return-value]


def _percent(then: float | None, now: float | None) -> float | None:
    return 100 * (now - then) / then if then and now is not None else None


def _points(then: float | None, now: float | None) -> str:
    """The change of a share, in percentage points."""
    if then is None or now is None:
        return "Not known"
    if abs(now - then) < 0.05:
        return "The same"
    return f"{figure(abs(now - then))} points {'more' if now > then else 'fewer'}"


def _change(percent: float | None) -> str:
    if percent is None:
        return "Not known"
    if abs(percent) < 0.05:
        return "The same"
    return f"{figure(abs(percent), '%')} {'slower' if percent > 0 else 'faster'}"


def metric(name: str) -> tuple[str, str]:
    """The title and unit of a host metric, such as "Disk read time" and "ms"."""
    title = HOST_METRICS.get(name, name)
    if title.endswith(")") and " (" in title:
        text, unit = title[:-1].rsplit(" (", 1)
        return text, unit
    return title, ""


def parts(found: Row, level: int = 1, whole: bool = True) -> list[Part]:
    """All sections, or only the short set that a run report has."""
    made = _Trends(found, level)
    made.coverage()
    made.verdict()
    sections: tuple[Callable[[], None], ...] = (made.network, made.logons, made.hosts, made.probes)
    if whole:
        sections += (made.failures, made.worst, made.comparison)
    for section in sections:
        section()
    for note in found["notes"]:
        made.say(note, "note")
    return made.parts
