"""Made-up trend records for sample data: the same moment always gives the same numbers.

The two incidents lie a fixed number of days before today, well outside what a collection reports again.

A run and a scheduled collection report the last hours again, so a record keeps its key and its values
however often it is made."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from app import db, demo_site, trends
from app.demo_site import SLOW_DISK, Hospital, Person
from app.models import Site

Record = dict[str, Any]
STEP = timedelta(minutes=15)
NETWORK_DAYS_AGO = 9
DISK_DAYS_AGO = 4
RTT = {"main": 34, "clinic": 58, "remote": 86}
TARGETS = ("SAMPLE-DDC01:80", "SAMPLE-DDC02:80", "SAMPLE-SF01:443", "SAMPLE-LIC01:27000")
PINGED = ("SAMPLE-DDC01",)
SOURCES = ("SAMPLE-RDS-E01", "SAMPLE-RDS-O01")
# {collection source: record kind}
KINDS = {
    "latency": "session_latency",
    "logons": "logon",
    "failures": "failure",
    "hosts": "host_sample",
    "probes": "probe",
}


def last_step(at: datetime) -> datetime:
    return at.replace(minute=at.minute - at.minute % 15, second=0, microsecond=0)


def sampled(hospital: Hospital) -> list[demo_site.Machine]:
    """The session hosts the site measures: a few of them, which keeps the summary quick."""
    shared = [m for m in hospital.machines if m.group.multi]
    return [m for m in shared if m.group.code == "E"][:4] + [m for m in shared if m.group.code != "E"][:1]


class History:
    """Every record of one made-up hospital, by the quarter of an hour it belongs to."""

    def __init__(self, hospital: Hospital) -> None:
        self.hospital = hospital
        self.zone = ZoneInfo(hospital.site.get("timezone"))
        today = demo_site.now().astimezone(self.zone).date()
        self.network_down = self._incident(today, NETWORK_DAYS_AGO, 10, 2.5)
        self.disk_slow = self._incident(today, DISK_DAYS_AGO, 13, 3)
        self._shifts: dict[date, list[tuple[Person, datetime, datetime]]] = {}

    def _incident(self, today: date, days: int, hour: int, hours: float) -> tuple[datetime, datetime]:
        """On a working day, so that enough people are at work to show it."""
        day = today - timedelta(days=days)
        while day.weekday() > 4:
            day -= timedelta(days=1)
        start = datetime(day.year, day.month, day.day, hour, tzinfo=self.zone).astimezone(UTC)
        return start, start + timedelta(hours=hours)

    def steps(self, start: datetime, end: datetime) -> Iterator[datetime]:
        at = last_step(start)
        while at < end:
            if at >= start:
                yield at
            at += STEP

    def shifts(self, day: date) -> list[tuple[Person, datetime, datetime]]:
        """Who works that day, with sign-in and sign-out time."""
        if day not in self._shifts:
            found = []
            midnight = datetime(day.year, day.month, day.day, tzinfo=self.zone).astimezone(UTC)
            for person in self.hospital.people:
                pick = self.hospital.rng("shift", person.name, day)
                chance = 0.88 if day.weekday() < 5 else (0.6 if person.works_weekends else 0.0)
                if pick.random() < chance:
                    begins = midnight + timedelta(
                        seconds=round(3600 * (person.starts + pick.uniform(-0.3, 0.3)))
                    )
                    found.append((person, begins, begins + timedelta(hours=person.hours)))
            self._shifts[day] = found
        return self._shifts[day]

    def _peak(self, at: datetime) -> float:
        """0 to 1: how far into the morning rush, highest at 07:15 on working days."""
        local = at.astimezone(self.zone)
        if local.weekday() > 4:
            return 0.0
        return max(0.0, 1 - abs(local.hour + local.minute / 60 - 7.4) / 1.6)

    def _during(self, window: tuple[datetime, datetime], at: datetime) -> bool:
        return window[0] <= at < window[1]

    # Records of one quarter of an hour ---------------------------------------
    def latency(self, at: datetime) -> list[Record]:
        pick = self.hospital.rng("latency", at.timestamp())
        peak, day = self._peak(at), at.astimezone(self.zone).date()
        down, slow = self._during(self.network_down, at), self._during(self.disk_slow, at)
        found = []
        for person, begins, ends in self.shifts(day - timedelta(days=1)) + self.shifts(day):
            # Each session is read every half hour, half of them each time, which keeps the history small
            turn = int(person.name[-1]) + int(at.timestamp() // STEP.total_seconds())
            if not begins <= at < ends or turn % 2:
                continue
            rtt = RTT[person.place] * pick.lognormvariate(0, 0.16) * (1 + 0.55 * peak)
            one_way = rtt * pick.uniform(0.3, 0.4)
            if down and person.place == "clinic":
                rtt, one_way = rtt + pick.uniform(190, 320), one_way + pick.uniform(85, 140)
            elif slow and person.machine.short == SLOW_DISK:
                rtt, one_way = rtt + pick.uniform(170, 330), pick.uniform(5, 13)
            elif pick.random() < 0.004:
                rtt += pick.uniform(120, 260)
            found.append(
                {
                    "session_key": f"sample-{person.name.rsplit('.', 1)[-1]}-{begins:%Y%m%d%H%M}",
                    "at": at,
                    "rtt_ms": round(rtt),
                    "latency_ms": round(one_way),
                    "source": "session",
                }
                | _who(person)
            )
        return found

    def logons(self, at: datetime) -> list[Record]:
        found = []
        for person, begins, _ends in self.shifts(at.astimezone(self.zone).date()):
            if not at <= begins < at + STEP:
                continue
            pick, peak = self.hospital.rng("logon", person.name, begins), self._peak(begins)
            slow = self._during(self.disk_slow, begins) and person.machine.short == SLOW_DISK
            phases = {
                "brokering": pick.uniform(300, 900) * (1 + peak),
                "vm_start": pick.uniform(14000, 26000) if pick.random() < 0.04 else 0,
                "hdx": pick.uniform(700, 1500),
                "gpo": pick.uniform(2200, 4200) * (1 + 0.9 * peak),
                "profile_load": pick.uniform(2500, 5200) * (1 + 1.1 * peak) * (6 if slow else 1),
                "logon_scripts": pick.uniform(900, 2400),
                "interactive": pick.uniform(3000, 6000) * (1 + 0.5 * peak),
            }
            whole = {name: round(ms) for name, ms in phases.items()}
            found.append(
                {
                    "logon_key": f"sample-{person.name.rsplit('.', 1)[-1]}-{begins:%Y%m%d%H%M%S}",
                    "at": begins,
                    "total_ms": sum(whole.values()),
                    "phases": whole,
                }
                | _who(person)
            )
        return found

    def failures(self, at: datetime) -> list[Record]:
        pick = self.hospital.rng("failure", at.timestamp())
        found = []
        if self._during(self.network_down, at):
            clinic = [p for p in self.hospital.people if p.place == "clinic"]
            found += [("Connection timed out", p.machine) for p in pick.sample(clinic, min(3, len(clinic)))]
        busy = 8 <= at.astimezone(self.zone).hour < 18
        if pick.random() < (0.06 if busy else 0.012):
            lost = next(m for m in self.hospital.machines if m.lost)
            other = pick.choice(self.hospital.machines)
            found.append(
                ("Registration timed out", lost) if pick.random() < 0.6 else ("Connection timed out", other)
            )
        return [
            {
                "failure_key": f"sample-{at:%Y%m%d%H%M}-{number}",
                "at": at + timedelta(seconds=pick.randrange(900)),
                "reason": reason,
                "machine": f"SAMPLE\\{machine.short}",
                "delivery_group": machine.group.name,
            }
            for number, (reason, machine) in enumerate(found)
        ]

    def hosts(self, at: datetime) -> list[Record]:
        pick, peak = self.hospital.rng("host", at.timestamp()), self._peak(at)
        hour = at.astimezone(self.zone).hour
        load = 1.0 if 7 <= hour < 17 else 0.35
        slow = self._during(self.disk_slow, at)
        after = at >= self.disk_slow[1]
        found = []
        for machine in sampled(self.hospital):
            epic, bad = machine.group.code == "E", machine.short == SLOW_DISK
            read, write, queue = (
                pick.uniform(1.5, 4),
                pick.uniform(2, 5) * (1 + 0.5 * peak),
                pick.uniform(0, 0.6),
            )
            if bad and slow:
                read, write, queue = pick.uniform(38, 70), pick.uniform(55, 95), pick.uniform(8, 19)
            elif bad and after:
                read, write, queue = pick.uniform(16, 20), pick.uniform(17, 24), pick.uniform(1.5, 3)
            metrics = {
                "disk_read_ms": read,
                "disk_write_ms": write,
                "disk_queue": queue,
                "cpu_percent": min(97, (pick.uniform(24, 42) + 22 * peak) * load + 6),
                "memory_percent": 38 + pick.uniform(18, 26) * load,
                "security_cpu": pick.uniform(0.8, 2.4) * (1 + peak),
                "security_memory_mb": pick.uniform(280, 360),
                "imprivata_cpu": pick.uniform(0.1, 0.6) * load,
                "imprivata_memory_mb": pick.uniform(140, 190),
                "browser_count": round(pick.uniform(18, 40) * load),
                "browser_cpu": pick.uniform(3, 9) * load,
                "browser_memory_mb": pick.uniform(2600, 5200) * load,
                "epic_count": round(pick.uniform(9, 16) * load) if epic else 0,
                "epic_cpu": pick.uniform(7, 14) * load if epic else 0,
                "epic_memory_mb": pick.uniform(4200, 7200) * load if epic else 0,
            }
            rounded = {name: round(value, 1) for name, value in metrics.items()}
            found.append({"host": machine.dns, "at": at, "metrics": rounded})
        return found

    def probes(self, at: datetime) -> list[Record]:
        pick = self.hospital.rng("probe", at.timestamp())
        found = []
        for source in SOURCES:
            for target in (*TARGETS, *(f"{host} (ping)" for host in PINGED)):
                middle = pick.uniform(0.4, 1.4)
                found.append(
                    {
                        "source": f"{source}.{demo_site.DNS}",
                        "target": target,
                        "at": at,
                        "attempts": 5,
                        "failures": 1 if pick.random() < 0.002 else 0,
                        "p50_ms": round(middle, 2),
                        "p95_ms": round(middle * pick.uniform(1.2, 2.4), 2),
                    }
                )
        return found

    def between(self, source: str, start: datetime, end: datetime) -> list[Record]:
        make: Callable[[datetime], list[Record]] = getattr(self, source)
        return [r for at in self.steps(start, end) for r in make(at) if start <= r["at"] < end]


def _who(person: Person) -> Record:
    return {
        "user": person.name,
        "machine": f"SAMPLE\\{person.machine.short}",
        "delivery_group": person.machine.group.name,
        "client_address": person.address,
    }


# Filling the trend tables ----------------------------------------------------
def seed(conn: psycopg.Connection[Any], site: Site, hash_key: bytes, days: int = 30) -> None:
    end = last_step(demo_site.now())
    start = end - timedelta(days=days)
    history = History(Hospital(site))
    _set_up(conn, site)
    for source, kind in KINDS.items():
        table, _key, make = trends._BUILDERS[kind]
        rows = [
            {"site_id": site.id, "at": r["at"]} | make(r, hash_key)
            for r in history.between(source, start, end)
        ]
        _copy(conn, table, rows)
        _copy(conn, "collections", _collections(site, source, start, end, len(rows)))
        conn.execute(sql.SQL("ANALYZE {}").format(sql.Identifier(table)))  # or the summary reads it slowly
    trends.rollup(conn, end)


def _set_up(conn: psycopg.Connection[Any], site: Site) -> None:
    """The Trends page shows hosts and connection tests only for a site that has them in its settings."""
    hosts = [m.dns for m in sampled(Hospital(site))]
    targets = [target.rsplit(":", 1) for target in TARGETS]
    made = {
        "sampled_hosts": hosts,
        "probe_sources": [f"{source}.{demo_site.DNS}" for source in SOURCES],
        "tcp_targets": [{"host": host, "port": int(port)} for host, port in targets],
        "ping_targets": list(PINGED),
    }
    site.config.update({key: value for key, value in made.items() if not site.config.get(key)})
    conn.execute("UPDATE sites SET config = %s WHERE id = %s", (Jsonb(site.config), site.id))


def _collections(site: Site, source: str, start: datetime, end: datetime, rows: int) -> list[Record]:
    """One entry for each quarter of an hour. One reading failed, and the next one caught up."""
    count = int((end - start) / STEP)
    failed = count // 2 if source == "latency" else -1
    each, more = divmod(rows, count - (failed >= 0))
    found = []
    for number in range(count):
        at = start + number * STEP
        bad = number == failed
        found.append(
            {
                "site_id": site.id,
                "source": source,
                "window_start": at - STEP if number == failed + 1 and failed >= 0 else at,
                "window_end": at + STEP,
                "status": "failed" if bad else "ok",
                "rows": 0 if bad else each + (number - (number > failed >= 0) < more),
                "error": "Citrix Monitor did not answer in time" if bad else None,
            }
        )
    return found


def _copy(conn: psycopg.Connection[Any], table: str, rows: list[Record]) -> None:
    if not rows:
        return
    columns = list(rows[0])
    query = sql.SQL("COPY {} ({}) FROM STDIN").format(
        sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, columns))
    )
    with conn.cursor() as cur, cur.copy(query) as copy:
        for row in rows:
            copy.write_row([db._adapt(row[c]) for c in columns])
