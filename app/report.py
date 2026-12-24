"""Builds the run report and the trend report. The files themselves are written by report_html and report_docx."""

from __future__ import annotations

import base64
import re
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

import psycopg

from app import catalog, report_trends, settings, sites, trends
from app.models import Site
from app.packs.output import LISTED, health_score
from app.report_docx import to_docx
from app.report_html import to_html
from app.report_mask import Masker
from app.report_model import (
    STATUS_TEXT,
    STATUSES,
    Heading,
    Mark,
    Part,
    Report,
    Table,
    Text,
    Tiles,
    clean,
    joined,
    moment,
    plural,
    size,
)
from app.report_texts import meaning
from app.runs import RunConflict

__all__ = ["ReportSpec", "build", "to_docx", "to_html"]

Conn = psycopg.Connection[Any]
Row = dict[str, Any]

# Most rows in one report, so a site with thousands of machines still gives a file that opens. Every
# shortened list says how many rows there are.
MOST_PROBLEMS = 2000  # each for errors, warnings and unknowns
MOST_RESULTS = 6000
MOST_PROFILES = 25  # largest
MOST_ISSUES = 500
MOST_NAMES = 100
STILL_BUSY = ("queued", "running")
STOPPED = {
    "failed": "The run failed, so this report is not complete.",
    "cancelled": "The run was cancelled, so this report is not complete.",
    "interrupted": "The run was interrupted, so this report is not complete.",
}
RUN_STATUS = {
    "done": "Finished",
    "done_with_unknowns": "Finished, with unknown values",
    "failed": "Failed",
    "cancelled": "Cancelled",
    "interrupted": "Interrupted",
}
UNITS = {"gb": "GB", "ms": "ms", "percent": "%", "days": "days", "hours": "hours", "minutes": "minutes"}
SESSION_CHECKS = ("NET-01", "NET-02", "NET-03")
USER_LISTS = ("VDI-43", "RDS-54")
USER_KEYS = ("user", "brokering_user")
SESSION_USER, SESSION_MACHINE = "STK-10", "STK-07"
SESSION_PACKS = ("stuck", "protocol")
# Citrix names a session by a number, or in Citrix Cloud by a long code
SESSION_ID = re.compile(r"\d+|[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
UTC_TEXT = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d UTC")
# A stored time in a place. Two equal places get a number behind them, such as " (2)".
REPEATED = re.compile(r"(.*?)((?: \(\d+\))?)", re.DOTALL)
TIME_PART = re.compile(r"(\d{4}-\d\d-\d\d[T ]\d\d:\d\d\S*)( \(\d+\))?")


@dataclass(frozen=True)
class ReportSpec:
    """A run report when `run_id` is given, else a trend report for `site_id` from `start` to `end`."""

    run_id: uuid.UUID | None = None
    errors_only: bool = False
    mask_users: bool = False
    trend_days: int = 0
    site_id: int | None = None
    start: datetime | None = None
    end: datetime | None = None
    compare: bool = False
    made_by: str | None = None  # the name the person gave, for a trend report


def build(conn: Conn, spec: ReportSpec) -> Report:
    if spec.run_id:
        return _RunReport(conn, spec, spec.run_id).build()
    return _trend_report(conn, spec)


def _logo(conn: Conn) -> bytes:
    return base64.b64decode(settings.stored(conn)["report"]["logo_png_base64"] or "")


def _file_name(kind: str, site: str, at: datetime) -> str:
    name = re.sub(r"[^A-Za-z0-9]+", "-", site).strip("-")[:60] or "site"
    return f"citrix-{kind}-{name}-{at:%Y-%m-%d-%H%M}"


def _now(zone: tzinfo) -> str:
    return f"{moment(datetime.now(UTC), zone)} {_zone_name(zone)}"


def _zone_name(zone: tzinfo) -> str:
    return str(zone)


# Trend report ------------------------------------------------------------------
def _trend_report(conn: Conn, spec: ReportSpec) -> Report:
    if spec.site_id is None or spec.start is None or spec.end is None:
        raise ValueError("A trend report needs a site and a period")
    site = sites.load(conn, spec.site_id)
    found = trends.summarize(conn, site, spec.start, spec.end, spec.compare)
    zone = ZoneInfo(found["timezone"])
    period = f"{moment(found['start'], zone)} to {moment(found['end'], zone)}, {_zone_name(zone)}"
    who = "Not stated" if not spec.made_by else "Hidden" if spec.mask_users else spec.made_by
    about = Table(
        "About this report",
        ("What", "Value"),
        [
            ("Site", site.name),
            ("Period", period),
            ("Made by (stated, not verified)", who),
            *((_limit_name(n), _limit_value(n, v)) for n, v in found["limits"].items()),
        ],
        (40, 60),
    )
    return Report(
        title=f"Citrix trends: {clean(site.name)}",
        subtitle=period,
        sample=site.kind == "demo",
        made=_now(zone),
        file_name=_file_name("trends", site.name, found["end"].astimezone(zone)),
        parts=[*report_trends.parts(found), Heading("About this report"), about],
        logo_png=_logo(conn),
        headline=found["verdict"]["text"],
    )


# Run report --------------------------------------------------------------------
def fair_cap(counts: list[int], most: int) -> int:
    """The most rows for each group, so that all groups together stay within `most`. At least one."""
    if sum(counts) <= most:
        return max(counts, default=0)
    low, high = 1, max(counts)
    while low < high:
        middle = (low + high + 1) // 2
        low, high = (middle, high) if sum(min(c, middle) for c in counts) <= most else (low, middle - 1)
    return low


class _RunReport:
    def __init__(self, conn: Conn, spec: ReportSpec, run_id: uuid.UUID) -> None:
        self.conn, self.spec, self.id = conn, spec, run_id
        run = conn.execute("SELECT * FROM runs WHERE id = %s", (run_id,)).fetchone()
        if not run:
            raise sites.NotFound("That run does not exist")
        if run["status"] in STILL_BUSY:
            raise RunConflict("The run has not finished yet")
        self.run = run
        self.site = self._site()
        self.zone: tzinfo = ZoneInfo(self.site.get("timezone")) if self.site else UTC
        self.checks = catalog.checks()
        self.packs = catalog.all_packs()
        self.order = {check: i for i, check in enumerate(self.checks)}
        self.by_check: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
        for row in conn.execute(
            "SELECT pack, check_id, status, count(*) AS n FROM results WHERE run_id = %s GROUP BY 1, 2, 3",
            (run_id,),
        ).fetchall():
            self.by_check[row["pack"], row["check_id"]][row["status"]] = row["n"]
        self.counts: Counter[str] = sum(self.by_check.values(), Counter())
        self.mask = self._masker()
        self.sessions = self._sessions()
        self.parts: list[Part] = []

    def _site(self) -> Site | None:
        if self.run["site_id"] is None:
            return None
        return sites.load(self.conn, self.run["site_id"])

    def build(self) -> Report:
        name = self.run["site_name"]
        headline = self._headline()
        self._summary(headline)
        self._problems()
        self._unknowns()
        self._results()
        self._profiles()
        self._trends()
        self._scope()
        self._who()
        started = self.run["started_at"]
        return Report(
            title=f"Citrix health report: {clean(name)}",
            subtitle=f"{moment(started, self.zone)} {_zone_name(self.zone)}",
            sample=self.run["site_kind"] == "demo",
            made=_now(self.zone),
            file_name=_file_name("health", name, started.astimezone(self.zone)),
            parts=self.parts,
            logo_png=_logo(self.conn),
            counts={s: self.counts[s] for s in STATUSES},
            headline=headline,
        )

    # User names -----------------------------------------------------------------
    def _masker(self) -> Masker:
        if not self.spec.mask_users:
            return Masker((), "", on=False)
        machines = {
            r["name"]
            for r in self._read(
                "SELECT DISTINCT split_part(split_part(entity, '|', 1), '.', 1) AS name FROM results"
                " WHERE run_id = %s AND pack NOT IN ('profiles', 'logons')"
            )
        }
        names = {n.strip() for n in self._names() if n and n.strip()}
        short = {m.rsplit("\\", 1)[-1] for m in machines}
        return Masker(names, str(self.id), machines=short)

    def _read(self, query: str, *more: Any) -> list[Row]:
        return self.conn.execute(query, (self.id, *more)).fetchall()  # type: ignore[arg-type]

    def _names(self) -> Iterator[str]:
        yield from (self.run["account"] or "", self.run["operator"] or "")
        for row in self._read("SELECT DISTINCT username FROM profiles WHERE run_id = %s"):
            yield row["username"]
        for row in self._read(
            "SELECT DISTINCT split_part(entity, '|', 2) AS n FROM results WHERE run_id = %s AND check_id = ANY(%s)"
            " UNION SELECT DISTINCT regexp_replace(split_part(entity, '|', 3), ' \\(\\d+\\)$', '') FROM results"
            " WHERE run_id = %s AND check_id LIKE 'FAIL-%%'"
            " UNION SELECT entity FROM results WHERE run_id = %s AND check_id = 'LOG-11'"
            " UNION SELECT split_part(entity, '|', 1) FROM results"
            " WHERE run_id = %s AND pack = 'profiles' AND (entity LIKE '%%|%%' OR check_id = ANY(%s))",
            list(SESSION_CHECKS),
            self.id,
            self.id,
            self.id,
            ["PRO-08", "PRO-12"],
        ):
            if not row["n"].startswith("\\\\"):
                yield row["n"]
        for key in USER_KEYS:
            # The key comes first in the query, so this one does not go through _read
            for row in self.conn.execute(
                "SELECT DISTINCT value ->> %s AS n FROM results"
                " WHERE run_id = %s AND jsonb_typeof(value) = 'object'",
                (key, self.id),
            ).fetchall():
                if row["n"]:
                    yield row["n"]
        for row in self._read(
            "SELECT DISTINCT jsonb_array_elements_text(value) AS n FROM results"
            " WHERE run_id = %s AND check_id = ANY(%s) AND jsonb_typeof(value) = 'array'",
            list(USER_LISTS),
        ):
            yield row["n"]
        for row in self._read(
            "SELECT DISTINCT value #>> '{}' AS n FROM results"
            " WHERE run_id = %s AND check_id IN ('FAIL-04', 'FAIL-05') AND jsonb_typeof(value) = 'string'"
        ):
            yield row["n"]

    # What the results say ----------------------------------------------------------
    def _title(self, check: str) -> str:
        known = self.checks.get(check)
        return known.title if known else check

    def _headline(self) -> str:
        errors, warnings, unknown = (self.counts[s] for s in ("error", "warning", "unknown"))
        found = joined([plural(n, w) for n, w in ((errors, "error"), (warnings, "warning")) if n])
        verb = "was" if errors + warnings == 1 else "were"
        if not self.counts.total():
            text = "Nothing was checked."
        elif found:
            text = f"{found} {verb} found."
            if unknown:
                text += f" {plural(unknown, 'value')} could not be read."
        elif unknown and not self.counts["ok"] + self.counts["info"]:
            text = f"Nothing could be read: {plural(unknown, 'value')} unknown."
        elif unknown:
            text = f"No problems were found in what could be read, but {plural(unknown, 'value')} could not be read."
        elif self.counts["ok"] + self.counts["info"]:
            text = "No problems were found."
        else:
            text = "None of the checks applies here."
        return " ".join(p for p in (STOPPED.get(self.run["status"]), text) if p)

    def _summary(self, headline: str) -> None:
        found = health_score(dict(self.counts))
        score = "Not available" if found["score"] is None else f"{found['score']} of 100"
        self.parts += [Heading("Result"), Text(headline, "lead")]
        if self.run["message"]:
            self.parts.append(Text(self.mask.text(self.run["message"])))
        self.parts.append(Tiles(tuple((STATUS_TEXT[s], f"{self.counts[s]:,}", s) for s in STATUSES)))
        self.parts.append(
            Tiles(
                (("Health score", score, ""), ("Results that could be judged", f"{found['coverage']}%", ""))
            )
        )
        self.parts.append(
            Text(
                "The health score is 100 minus the share of errors among results that were judged OK, warning or"
                " error, rounded down. Unknown values are not in the score.",
                "note",
            )
        )
        if self.spec.errors_only:
            left = self.counts.total() - sum(self.counts[s] for s in LISTED)
            self.parts.append(
                Text(
                    f"Only errors, warnings and unknown values are shown. {plural(left, 'other result')} left out."
                )
            )
        if self.mask.on:
            self.parts.append(
                Text(
                    "User names are replaced. The same number is the same person within this report.", "note"
                )
            )

    def _rows(self, statuses: tuple[str, ...], most: int) -> tuple[list[Row], int, int]:
        """(rows in catalogue order, how many there are, most rows for one check). Worst status first."""
        groups = {k: sum(c[s] for s in statuses) for k, c in self.by_check.items()}
        counts = [n for n in groups.values() if n]
        cap = fair_cap(counts, most)
        rows = self.conn.execute(
            "SELECT pack, check_id, entity, status, text FROM ("
            " SELECT pack, check_id, entity, status, text, row_number() OVER (PARTITION BY pack, check_id"
            " ORDER BY array_position(%s::text[], status), entity) AS place FROM results"
            " WHERE run_id = %s AND status = ANY(%s)) AS ranked WHERE place <= %s",
            (list(statuses), self.id, list(statuses), cap),
        ).fetchall()
        rank = {s: i for i, s in enumerate(statuses)}
        last = len(self.order)
        rows.sort(
            key=lambda r: (self.order.get(r["check_id"], last), r["check_id"], rank[r["status"]], r["entity"])
        )
        return rows, sum(counts), cap

    def _shortened(self, shown: int, total: int, cap: int, what: str) -> None:
        if shown < total:
            self.parts.append(
                Text(
                    f"Shortened: {shown:,} of {total:,} {what} are shown, at most {cap:,} for each check."
                    " The table of counts for each check has all of them.",
                    "note",
                )
            )

    def _problems(self) -> None:
        self.parts.append(Heading("Problems"))
        kinds = ("error", "warning")
        if not any(self.counts[k] for k in kinds):
            self.parts.append(Text("None were found."))
        for status in kinds:
            rows, total, cap = self._rows((status,), MOST_PROBLEMS)
            if not rows:
                continue
            title = {"error": "Errors", "warning": "Warnings"}[status]
            self.parts.append(Heading(f"{title} ({total:,})", 2))
            self._shortened(len(rows), total, cap, title.lower())
            table: list[tuple[str | Mark, ...]] = [
                (Mark(status), self._title(r["check_id"]), self._where(r), self._said(r), self._means(r))
                for r in rows
            ]
            columns = ("Status", "Check", "Where", "Result", "What it means")
            self.parts.append(Table(title, columns, table, (12, 17, 21, 24, 26)))

    def _means(self, row: Row) -> str:
        return meaning(self._title(row["check_id"]))

    def _unknowns(self) -> None:
        self.parts.append(Heading(f"Unknown values ({self.counts['unknown']:,})"))
        if not self.counts["unknown"]:
            self.parts.append(Text("Every value that applies could be read."))
            return
        self.parts.append(
            Text("These values could not be read. They are not good and not bad: nobody knows.")
        )
        rows, total, cap = self._rows(("unknown",), MOST_PROBLEMS)
        self._shortened(len(rows), total, cap, "unknown values")
        table: list[tuple[str | Mark, ...]] = [
            (Mark("unknown"), self._title(r["check_id"]), self._where(r), self._said(r)) for r in rows
        ]
        self.parts.append(
            Table("Unknown values", ("Status", "Check", "Where", "Reason"), table, (13, 22, 28, 37))
        )

    def _results(self) -> None:
        self.parts.append(Heading("Results by group of checks"))
        chosen = tuple(s for s in STATUSES if s in LISTED or not self.spec.errors_only)
        rows, total, cap = self._rows(chosen, MOST_RESULTS)
        self._shortened(len(rows), total, cap, "results")
        packs: dict[str, list[Row]] = defaultdict(list)
        for row in rows:
            packs[row["pack"]].append(row)
        known = [p for p in self.packs if p in self.run["packs"] or p in packs]
        for pack in [*known, *sorted(set(packs) - set(known))]:
            self._pack(pack, packs[pack], len(rows) < total)

    def _pack(self, pack: str, rows: list[Row], shortened: bool) -> None:
        title = self.packs[pack].title if pack in self.packs else pack
        self.parts.append(Heading(title, 2))
        checks = sorted(
            ((c, n) for (p, c), n in self.by_check.items() if p == pack),
            key=lambda item: (self.order.get(item[0], len(self.order)), item[0]),
        )
        if not checks:
            self.parts.append(Text("This group has no results."))
            return
        if shortened:
            counted: list[tuple[str | Mark, ...]] = [
                (self._title(c), *(f"{n[s]:,}" for s in STATUSES)) for c, n in checks
            ]
            columns = ("Check", *(STATUS_TEXT[s] for s in STATUSES))
            self.parts.append(
                Table(
                    f"{title}: counts for each check",
                    columns,
                    counted,
                    (28, *[12] * 6),
                    frozenset(range(1, 7)),
                )
            )
        if not rows:
            self.parts.append(Text("This group has no errors, warnings or unknown values."))
            return
        table: list[tuple[str | Mark, ...]] = [
            (self._title(r["check_id"]), self._where(r), Mark(r["status"]), self._said(r)) for r in rows
        ]
        self.parts.append(
            Table(f"{title}: results", ("Check", "Where", "Status", "Result"), table, (24, 28, 14, 34))
        )

    def _text(self, row: Row) -> str:
        if self.mask.on and row["check_id"] in ("FAIL-04", "FAIL-05") and row["status"] == "info":
            return self.mask.name(row["text"])
        return self.mask.text(row["text"] or "")

    def _said(self, row: Row) -> str:
        """The text of a result. A text that is only a time is in the zone of the site, as the places are."""
        text = self._text(row)
        return self._time(f"{text[:-4]}Z") if UTC_TEXT.fullmatch(text) else text

    def _time(self, text: str) -> str:
        """2026-12-23T21:48:00Z in the zone of the site. Any other text stays as it is."""
        found = TIME_PART.fullmatch(text)
        if not found:
            return text
        try:
            at = datetime.fromisoformat(found[1])
            return moment(at if at.tzinfo else at.replace(tzinfo=UTC), self.zone) + (found[2] or "")
        except (ValueError, OverflowError):  # a year such as 1 has no time in another zone
            return text

    def _sessions(self) -> dict[str, str]:
        """{session number: "Session 9102 of somebody on a machine"}, with what this run could read."""
        users: dict[str, str] = {}
        machines: dict[str, str] = {}
        for row in self._read(
            "SELECT check_id, entity, value FROM results WHERE run_id = %s AND check_id = ANY(%s)",
            [SESSION_USER, SESSION_MACHINE],
        ):
            uid, value = row["entity"], row["value"]
            if row["check_id"] == SESSION_MACHINE and isinstance(value, str):
                # Without its domain, or DOMAIN\\machine would be masked as if it were a user
                machines[uid] = self.mask.text(value.rsplit("\\", 1)[-1] if self.mask.on else value)
            elif row["check_id"] == SESSION_USER and isinstance(value, dict):
                users[uid] = self.mask.name(next((value[k] for k in USER_KEYS if value.get(k)), ""))
        return {
            uid: f"Session {uid}"
            + (f" of {users[uid]}" if users.get(uid) else "")
            + (f" on {machines[uid]}" if machines.get(uid) else "")
            for uid in {**users, **machines}
        }

    def _where(self, row: Row) -> str:
        """The place of a result for a reader: a session by its user and machine, a time in the zone of the site."""
        entity = row["entity"]
        if row["pack"] in SESSION_PACKS and SESSION_ID.fullmatch(entity):
            return self.sessions.get(entity, f"Session {entity}")
        return " | ".join(self._time(part) for part in self._entity(row).split(" | "))

    def _entity(self, row: Row) -> str:
        """The place of a result as stored. Some places hold a user name as a part of their own."""
        entity, check = row["entity"], row["check_id"]
        names = entity.split("|")
        if self.mask.on:
            if check in SESSION_CHECKS and len(names) >= 3:
                names[1:-1] = [self.mask.name("|".join(names[1:-1]))]
            elif check.startswith("FAIL-") and len(names) >= 3:
                who, number = REPEATED.fullmatch("|".join(names[2:])).groups()  # type: ignore[union-attr]
                names[2:] = [self.mask.name(who) + number]
            elif check == "LOG-11" or (check in ("PRO-08", "PRO-12") and len(names) == 1):
                names = [self.mask.name(entity)] if "\\\\" not in entity else names
            elif row["pack"] == "profiles" and len(names) == 2 and not names[0].startswith("\\\\"):
                names = [self.mask.name(names[0]), self._path(names[1], names[0])]
        return " | ".join(self.mask.text(n) for n in names)

    def _path(self, path: str, user: str) -> str:
        """\\\\server\\share\\folder: only the last folder can be the user's own."""
        if "\\" not in path:
            return path
        root, _, folder = path.rpartition("\\")
        return f"{root}\\{self.mask.folder(folder, user)}"

    # Profiles -----------------------------------------------------------------------
    def _profiles(self) -> None:
        from app.routes import profiles

        if "profiles" not in self.run["packs"]:
            return
        rows = profiles._rows(self.conn, self.id)
        self.parts.append(Heading("User profiles"))
        if not rows:
            self.parts.append(Text("No profiles were found or read."))
            return
        if self.spec.errors_only:
            self.parts.append(Text(f"{plural(len(rows), 'profile')} left out of this report."))
            return
        read = [r["size_bytes"] for r in rows if r["size_bytes"] is not None]
        for row in rows:
            row["user"] = row["user"] or ""
        people = len({r["user"].casefold() for r in rows} - {""})
        self.parts.append(
            Tiles(
                (
                    ("Profiles", f"{len(rows):,}", ""),
                    ("Users", f"{people:,}", ""),
                    ("Size of those read", size(sum(read)) if read else "Not read", ""),
                    ("Size not read", f"{len(rows) - len(read):,}", ""),
                )
            )
        )
        rows.sort(key=lambda r: (r["size_bytes"] is None, -(r["size_bytes"] or 0), r["folder"]))
        largest = [r for r in rows if r["size_bytes"] is not None][:MOST_PROFILES]
        if largest:
            self._largest(largest, len(rows))
        self._issues(rows, profiles.ISSUES)

    def _user(self, row: Row) -> str:
        return self.mask.name(row["user"]) if row["user"] else "Not known"

    def _place(self, row: Row) -> str:
        return f"{self.mask.text(row['root_path'])}\\{self.mask.folder(row['folder'], row['user'])}"

    def _largest(self, rows: list[Row], total: int) -> None:
        table: list[tuple[str | Mark, ...]] = []
        for r in rows:
            inside = "Not known"
            if r["largest_folder"]:
                inside = f"{self.mask.text(r['largest_folder'])} ({size(r['largest_folder_bytes'])})"
            grown = "Not known" if r["growth_bytes"] is None else size(r["growth_bytes"])
            table.append(
                (
                    self._user(r),
                    self._place(r),
                    r["engine"],
                    size(r["size_bytes"]) + (" at least" if "incomplete" in r["issues"] else ""),
                    grown,
                    moment(r["last_write"], self.zone),
                    inside,
                )
            )
        self.parts.append(Heading("Largest profiles", 2))
        if len(rows) < total:
            self.parts.append(Text(f"The {len(rows)} largest of {total:,} profiles.", "note"))
        columns = ("User", "Folder", "Engine", "Size", "Growth", "Last write", "Largest known folder")
        self.parts.append(
            Table("Largest profiles", columns, table, (13, 23, 10, 11, 11, 13, 19), frozenset({3, 4}))
        )

    def _issues(self, rows: list[Row], titles: dict[str, str]) -> None:
        self.parts.append(Heading("Profile issues", 2))
        counts = Counter(issue for r in rows for issue in r["issues"])
        if not counts:
            self.parts.append(Text("None were found."))
            return
        counted: list[tuple[str | Mark, ...]] = [
            (t, f"{counts[i]:,}") for i, t in titles.items() if counts[i]
        ]
        self.parts.append(
            Table("Profiles for each issue", ("Issue", "Profiles"), counted, (70, 30), frozenset({1}))
        )
        bad = [r for r in rows if r["issues"]]
        if len(bad) > MOST_ISSUES:
            self.parts.append(
                Text(
                    f"Shortened: the {MOST_ISSUES} largest of {len(bad):,} profiles with an issue are shown.",
                    "note",
                )
            )
        table: list[tuple[str | Mark, ...]] = [
            (
                self._user(r),
                self._place(r),
                size(r["size_bytes"]),
                ", ".join(titles.get(i, i) for i in r["issues"]),
            )
            for r in bad[:MOST_ISSUES]
        ]
        columns = ("User", "Folder", "Size", "Issues")
        self.parts.append(Table("Profiles with an issue", columns, table, (18, 36, 14, 32), frozenset({2})))

    # Trends, scope and origin ----------------------------------------------------------
    def _trends(self) -> None:
        if not self.spec.trend_days:
            return
        self.parts.append(Heading(f"Trends over {plural(self.spec.trend_days, 'day')} before this run"))
        if self.site is None:
            self.parts.append(Text("Not available, because the site has been removed from the app."))
            return
        end = self.run["finished_at"] or self.run["started_at"]
        found = trends.summarize(self.conn, self.site, end - timedelta(days=self.spec.trend_days), end)
        self.parts += report_trends.parts(found, 2, whole=False)

    def _scope(self) -> None:
        self.parts.append(Heading("What was left out, and the limits used"))
        count = plural(self.run["excluded_count"], "machine or place", "machines and places")
        patterns = self.run["exclusions"]
        if patterns:
            self.parts.append(Text(f"{count} left out by the exclusion list of the site."))
            rows: list[tuple[str | Mark, ...]] = [(self.mask.text(p),) for p in patterns[:MOST_NAMES]]
            more = f", the first {MOST_NAMES} of {len(patterns):,}" if len(patterns) > MOST_NAMES else ""
            self.parts.append(Table(f"Exclusion list{more}", ("Name or pattern",), rows, (100,)))
        else:
            self.parts.append(
                Text("No machine or place was left out. The exclusion list of the site was empty.")
            )
        limits: list[tuple[str | Mark, ...]] = [
            (_limit_name(n), _limit_value(n, v)) for n, v in sorted((self.run["thresholds"] or {}).items())
        ]
        if limits:
            self.parts.append(Table("Limits used", ("Limit", "Value"), limits, (55, 45)))

    def _who(self) -> None:
        run = self.run
        ended = run["finished_at"]
        took = "Not known"
        if ended:
            seconds = int((ended - run["started_at"]).total_seconds())
            took = f"{seconds // 60} min {seconds % 60} s" if seconds >= 60 else f"{seconds} s"
        names = [self.packs[p].title if p in self.packs else p for p in run["packs"]]
        started = "By a schedule" if run["trigger"] == "schedule" else "By a person"
        rows: list[tuple[str | Mark, ...]] = [
            ("Site", run["site_name"]),
            ("Groups of checks", ", ".join(names)),
            ("Started", f"{moment(run['started_at'], self.zone)} {_zone_name(self.zone)}"),
            ("Took", took),
            ("Status", RUN_STATUS.get(run["status"], run["status"])),
            ("Who started it", started),
            (
                "Name (stated by the person, not verified)",
                self.mask.name(run["operator"] or "") or "Not stated",
            ),
            ("Account used", self.mask.name(run["account"] or "") or "None"),
            ("Computer that asked", run["client"] or "Not known"),
            ("Run number", str(self.id)),
            ("App version", settings.VERSION),
        ]
        self.parts += [Heading("Who ran it"), Table("Who ran it", ("What", "Value"), rows, (38, 62))]


def _limit_name(name: str) -> str:
    words = [w for w in name.split("_") if w not in UNITS]
    text = " ".join(words)
    text = re.sub(r"\b(cpu|rtt|vda|cpm|mcs|pvs|rds|ram)\b", lambda m: m[0].upper(), text)
    return text[:1].upper() + text[1:]


def _limit_value(name: str, value: Any) -> str:
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, list):
        return ", ".join(str(v) for v in value) or "None"
    unit = next((UNITS[w] for w in reversed(name.split("_")) if w in UNITS), "")
    return f"{value}{unit}" if unit == "%" else f"{value} {unit}".strip()


def findings(conn: Conn, run_id: uuid.UUID, mask_users: bool, most: int) -> dict[str, Any]:
    """The problems and unknown values of a run as plain rows, with the totals, for app.notify."""
    made = _RunReport(conn, ReportSpec(run_id=run_id, mask_users=mask_users), run_id)
    rows: list[Row] = []
    total = 0
    for status in ("error", "warning", "unknown"):  # the worst first, also when there is no room for all
        some, count, _ = made._rows((status,), most - len(rows))
        rows += some[: most - len(rows)]
        total += count
    return {
        "site": made.run["site_name"],
        "sample": made.run["site_kind"] == "demo",
        "at": made.run["finished_at"] or made.run["started_at"],
        "headline": made._headline(),
        "counts": {s: made.counts[s] for s in STATUSES},
        "total": total,
        # Places stay as stored: a log server matches on them, and shows times in a zone of its own
        "rows": [
            {
                "check_id": r["check_id"],
                "title": made._title(r["check_id"]),
                "entity": made._entity(r),
                "status": r["status"],
                "text": made._text(r),
            }
            for r in rows
        ],
    }
