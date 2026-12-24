"""Trend storage, hourly summaries, purge and the figures behind the Trends page.

Raw readings hold no name and no full client address. Every hour is also kept as a summary whose
histogram (steps of 5 percent) lets hours be added together, so hourly percentiles are never averaged.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import math
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from statistics import median
from typing import Any, Literal, LiteralString
from zoneinfo import ZoneInfo

from psycopg.rows import dict_row

from app import db
from app.models import RecordKind, Site

Conn = Any  # psycopg connection; rows are read as dictionaries whatever its row factory is
Cause = Literal["ok", "network", "host", "mixed", "unknown"]

LIMITS: dict[str, Any] = {
    "rtt_slow_ms": 150,
    "network_slow_ms": 80,
    "network_fast_ms": 30,
    "latency_unusable_ms": 64000,
    "coverage_min_percent": 80,
    "slow_samples_min": 30,
    "logon_slow_seconds": 30,
    "disk_latency_ms": 15,
}
PHASES: dict[str, str] = {
    "brokering": "Brokering",
    "vm_start": "Virtual machine start",
    "hdx": "HDX connection",
    "gpo": "Group policy",
    "profile_load": "Profile load",
    "logon_scripts": "Logon scripts",
    "interactive": "Interactive session",
}
DISK = ("disk_read_ms", "disk_write_ms")
WORST = 10
ENOUGH_TO_RANK = 10
DOMINANT = 0.6
SCATTER_POINTS = 500
DETAIL_HOURS = 26  # up to this long, single readings are used instead of hourly summaries
USER_DAYS = 30
HOURLY_STEP_DAYS = 92
HOUR = timedelta(hours=1)
ORIGIN = datetime(2000, 1, 1, tzinfo=UTC)
STEP = 1.05
ZERO_BIN = -9999
ROLLUP_LOCK = 7_203_100

TABLES: dict[str, LiteralString] = {
    "latency": "session_latency",
    "logons": "logons",
    "failures": "failures",
    "hosts": "host_samples",
    "probes": "probes",
}


def limit(site: Site, name: str) -> float:
    value = site.thresholds.get(name)
    return float(LIMITS[name] if value is None else value)


def classify_session(
    rtt_ms: float | None,
    latency_ms: float | None,
    slow: float = 150,
    network_slow: float = 80,
    network_fast: float = 30,
    unusable: float = 64000,
) -> Cause:
    """Why a session is slow. `latency_ms` is one way, as Citrix reports it, so it is doubled here."""
    if rtt_ms is None:
        return "unknown"
    if rtt_ms < slow:
        return "ok"
    if latency_ms is None or latency_ms <= 0 or latency_ms >= unusable:
        return "unknown"
    if 2 * latency_ms >= network_slow:
        return "network"
    return "host" if 2 * latency_ms < network_fast else "mixed"


def percentile(values: Iterable[float], share: float) -> float | None:
    """Linear percentile, the same as PostgreSQL percentile_cont. None for no values."""
    ordered = sorted(values)
    if not ordered:
        return None
    place = share * (len(ordered) - 1)
    low = math.floor(place)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (place - low)


# Storage -------------------------------------------------------------------


def privacy_hash(name: str | None, key: bytes) -> str | None:
    """Keyed hash of the account name. CORP\\JDoe, jdoe and jdoe@corp.example give the same hash."""
    plain = str(name or "").rsplit("\\", 1)[-1].split("@", 1)[0].strip().casefold()
    if not plain:
        return None
    return hmac.new(key, plain.encode(), hashlib.sha256).hexdigest()[:32]


def mask_address(address: str | None) -> str | None:
    """The /24 (IPv4) or /64 (IPv6) network of an address. None when it is not an address."""
    try:
        found = ipaddress.ip_address(str(address or "").strip().split("%", 1)[0])
    except ValueError:
        return None
    if isinstance(found, ipaddress.IPv6Address) and found.ipv4_mapped:
        found = found.ipv4_mapped
    return str(ipaddress.ip_network((found, 24 if found.version == 4 else 64), strict=False))


def store(conn: Conn, site: Site, kind: RecordKind, rows: list[dict], hash_key: bytes) -> int:
    """Save raw records, hashing names and masking addresses. Returns how many were new.

    A row already stored is left as it is. ValueError when a row has no key or time.
    """
    build = _BUILDERS.get(kind)
    if build is None:
        raise ValueError(f"{kind} is not a trend record")
    table, key, make = build
    ready = [{"site_id": site.id, "at": _when(row.get("at"))} | make(row, hash_key) for row in rows]
    return db.upsert(conn, table, ready, ("site_id", *key)) if ready else 0


def _when(value: Any) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime):
        raise ValueError("A trend record has no time")
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _key(row: dict, name: str) -> str:
    value = str(row.get(name) or "").strip()
    if not value:
        raise ValueError(f"A trend record has no {name}")
    return value


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return float(value) if 0 <= value < 2_000_000_000 else None


def _whole(value: Any) -> int | None:
    number = _number(value)
    return None if number is None else round(number)


def _who(row: dict, hash_key: bytes) -> dict[str, Any]:
    return {
        "user_hash": privacy_hash(row.get("user"), hash_key),
        "client_subnet": mask_address(row.get("client_address")),
        "machine": row.get("machine") or None,
        "delivery_group": row.get("delivery_group") or None,
    }


def _latency_row(row: dict, hash_key: bytes) -> dict[str, Any]:
    return _who(row, hash_key) | {
        "session_key": _key(row, "session_key"),
        "rtt_ms": _whole(row.get("rtt_ms")),
        "latency_ms": _whole(row.get("latency_ms")),
        "source": row.get("source") or "session",
    }


def _logon_row(row: dict, hash_key: bytes) -> dict[str, Any]:
    phases = row.get("phases") or {}
    return _who(row, hash_key) | {
        "logon_key": _key(row, "logon_key"),
        "total_ms": _whole(row.get("total_ms")),
        "phases": {name: _whole(phases.get(name)) for name in PHASES},
    }


def _host_row(row: dict, _hash_key: bytes) -> dict[str, Any]:
    metrics = {str(k): _number(v) for k, v in (row.get("metrics") or {}).items()}
    return {"host": _key(row, "host"), "metrics": metrics}


def _probe_row(row: dict, _hash_key: bytes) -> dict[str, Any]:
    return {
        "source": _key(row, "source"),
        "target": _key(row, "target"),
        "attempts": int(row["attempts"]),
        "failures": int(row["failures"]),
        "p50_ms": _number(row.get("p50_ms")),
        "p95_ms": _number(row.get("p95_ms")),
    }


def _failure_row(row: dict, _hash_key: bytes) -> dict[str, Any]:
    return {
        "failure_key": _key(row, "failure_key"),
        "reason": str(row.get("reason") or "Unknown"),
        "machine": row.get("machine") or None,
        "delivery_group": row.get("delivery_group") or None,
    }


_BUILDERS: dict[str, tuple[str, tuple[str, ...], Any]] = {
    "session_latency": ("session_latency", ("session_key", "at"), _latency_row),
    "logon": ("logons", ("logon_key",), _logon_row),
    "host_sample": ("host_samples", ("host", "at"), _host_row),
    "probe": ("probes", ("source", "target", "at"), _probe_row),
    "failure": ("failures", ("failure_key",), _failure_row),
}

# Readings: every raw table as (metric, dimension, at, value, slow) ----------

READINGS: dict[str, LiteralString] = {
    "latency": """
      SELECT m.metric, d.dimension, l.at, m.value, m.slow
      FROM session_latency l
      CROSS JOIN LATERAL (VALUES
        ('latency.rtt', l.rtt_ms::float8, l.rtt_ms >= %(rtt_slow_ms)s,
          l.source = 'session' AND l.rtt_ms > 0, true),
        ('latency.network', 2 * l.latency_ms::float8, 2 * l.latency_ms::float8 >= %(network_slow_ms)s,
          l.source = 'session' AND l.latency_ms > 0 AND l.latency_ms < %(latency_unusable_ms)s, false),
        ('latency.cause.' || CASE
            WHEN l.latency_ms IS NULL OR l.latency_ms <= 0
              OR l.latency_ms >= %(latency_unusable_ms)s THEN 'unknown'
            WHEN 2 * l.latency_ms::float8 >= %(network_slow_ms)s THEN 'network'
            WHEN 2 * l.latency_ms::float8 < %(network_fast_ms)s THEN 'host'
            ELSE 'mixed' END,
          1::float8, false, l.source = 'session' AND l.rtt_ms > 0 AND l.rtt_ms >= %(rtt_slow_ms)s, false),
        ('latency.machine_average', l.rtt_ms::float8, l.rtt_ms >= %(rtt_slow_ms)s,
          l.source = 'machine_average' AND l.rtt_ms > 0, false)
      ) m(metric, value, slow, used, split)
      CROSS JOIN LATERAL (VALUES
        ('', true), ('machine:' || l.machine, m.split), ('group:' || l.delivery_group, m.split),
        ('subnet:' || l.client_subnet, m.split)
      ) d(dimension, used)
      WHERE m.used AND d.used AND d.dimension IS NOT NULL
        AND l.site_id = %(site)s AND l.at >= %(start)s AND l.at < %(end)s""",
    "logons": """
      SELECT 'logons.total' AS metric, d.dimension, l.at, l.total_ms::float8 AS value,
        l.total_ms > 1000 * %(logon_slow_seconds)s AS slow
      FROM logons l
      CROSS JOIN LATERAL (
        SELECT '' AS dimension
        UNION ALL
        SELECT 'shift:' || w.label
        FROM unnest(%(shift_labels)s::text[], %(shift_starts)s::time[], %(shift_ends)s::time[])
          AS w(label, first, last),
          LATERAL (SELECT (l.at AT TIME ZONE %(tz)s)::time AS clock) c
        WHERE CASE WHEN w.first <= w.last THEN c.clock >= w.first AND c.clock < w.last
          ELSE c.clock >= w.first OR c.clock < w.last END
      ) d
      WHERE l.total_ms IS NOT NULL
        AND l.site_id = %(site)s AND l.at >= %(start)s AND l.at < %(end)s
      UNION ALL
      SELECT 'logons.phase.' || p.key, '', l.at, p.value::text::float8, false
      FROM logons l CROSS JOIN LATERAL jsonb_each(l.phases) p
      WHERE jsonb_typeof(p.value) = 'number'
        AND l.site_id = %(site)s AND l.at >= %(start)s AND l.at < %(end)s""",
    "failures": """
      SELECT 'failures.count' AS metric, d.dimension, f.at, 1::float8 AS value, false AS slow
      FROM failures f CROSS JOIN LATERAL (VALUES (''), ('reason:' || f.reason)) d(dimension)
      WHERE f.site_id = %(site)s AND f.at >= %(start)s AND f.at < %(end)s""",
    "hosts": """
      SELECT 'hosts.' || p.key AS metric, d.dimension, h.at, p.value::text::float8 AS value,
        p.key IN ('disk_read_ms', 'disk_write_ms')
          AND p.value::text::float8 > %(disk_latency_ms)s AS slow
      FROM host_samples h
      CROSS JOIN LATERAL (
        SELECT key, value FROM jsonb_each(h.metrics) e WHERE jsonb_typeof(e.value) = 'number' OFFSET 0
      ) p
      CROSS JOIN LATERAL (VALUES (''), ('machine:' || h.host)) d(dimension)
      WHERE h.site_id = %(site)s AND h.at >= %(start)s AND h.at < %(end)s""",
    "probes": """
      SELECT m.metric, 'probe:' || p.source || '>' || p.target AS dimension, p.at, m.value, false AS slow
      FROM probes p
      CROSS JOIN LATERAL (VALUES
        ('probes.median', p.p50_ms::float8), ('probes.p95', p.p95_ms::float8),
        ('probes.attempts', p.attempts::float8), ('probes.failures', p.failures::float8)
      ) m(metric, value)
      WHERE m.value IS NOT NULL AND p.site_id = %(site)s AND p.at >= %(start)s AND p.at < %(end)s""",
}


def _all(conn: Conn, query: LiteralString, params: dict[str, Any]) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(query, params).fetchall()


def _shifts(site: Site) -> list[tuple[str, time, time]]:
    found = []
    for window in site.get("shift_windows"):
        first, last = window.split("-")
        found.append((window, time.fromisoformat(first.strip()), time.fromisoformat(last.strip())))
    return found


def _params(site: Site, start: datetime, end: datetime) -> dict[str, Any]:
    shifts = _shifts(site)
    return {name: limit(site, name) for name in LIMITS} | {
        "site": site.id,
        "start": start,
        "end": end,
        "tz": site.get("timezone"),
        "origin": ORIGIN,
        "shift_labels": [s[0] for s in shifts],
        "shift_starts": [s[1] for s in shifts],
        "shift_ends": [s[2] for s in shifts],
    }


# Hourly summaries ----------------------------------------------------------


def rollup(conn: Conn, until: datetime) -> None:
    """Summarise every finished hour before `until` that is new or has gained readings. Safe to repeat."""
    until = _floor_hour(until)
    for row in _all(conn, "SELECT id, name, kind, config, thresholds FROM sites ORDER BY id", {}):
        site = Site(row["id"], row["name"], row["kind"], row["config"], row["thresholds"])
        _lock(conn, site)
        for source in TABLES:
            _summarise(conn, site, source, _changed_hours(conn, site, source, until), until)


def _lock(conn: Conn, site: Site) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", (ROLLUP_LOCK, site.id))


def _floor_hour(at: datetime) -> datetime:
    return at.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def _changed_hours(conn: Conn, site: Site, source: str, until: datetime) -> list[datetime]:
    """Hours to summarise. An hour with fewer readings than its summary was partly purged: leave it."""
    query: LiteralString = f"""
      SELECT r.hour FROM (
        SELECT date_bin('1 hour', at, %(origin)s) AS hour, count(*) AS n FROM {TABLES[source]}
        WHERE site_id = %(site)s AND at < %(until)s GROUP BY 1
      ) r LEFT JOIN trend_hourly t
        ON t.site_id = %(site)s AND t.metric = '_rows' AND t.dimension = %(source)s AND t.hour = r.hour
      WHERE t.hour IS NULL OR r.n > t.count OR (r.n = t.count AND NOT (t.extra->>'final')::boolean)
      ORDER BY 1"""  # noqa: S608 - the table name is a constant
    params = {"origin": ORIGIN, "site": site.id, "until": until, "source": source}
    return [r["hour"] for r in _all(conn, query, params)]


def _missing_hours(conn: Conn, site: Site, source: str, start: datetime, end: datetime) -> list[datetime]:
    """The quick form of _changed_hours for one period: hours with no summary, or not final when made."""
    query: LiteralString = f"""
      SELECT h.hour FROM generate_series(%(start)s::timestamptz, %(last)s::timestamptz, '1 hour') h(hour)
      WHERE NOT EXISTS (SELECT 1 FROM trend_hourly t WHERE t.site_id = %(site)s AND t.metric = '_rows'
          AND t.dimension = %(source)s AND t.hour = h.hour AND (t.extra->>'final')::boolean)
        AND EXISTS (SELECT 1 FROM {TABLES[source]} r
          WHERE r.site_id = %(site)s AND r.at >= h.hour AND r.at < h.hour + interval '1 hour')
      ORDER BY 1"""  # noqa: S608 - the table name is a constant
    params = {"start": start, "last": end - HOUR, "site": site.id, "source": source}
    return [r["hour"] for r in _all(conn, query, params)]


def _summarise(conn: Conn, site: Site, source: str, hours: list[datetime], until: datetime) -> None:
    days: dict[Any, list[datetime]] = defaultdict(list)
    for hour in hours:
        days[hour.astimezone(UTC).date()].append(hour)
    for some in days.values():
        _summarise_day(conn, site, source, some, until)


def _summarise_day(conn: Conn, site: Site, source: str, hours: list[datetime], until: datetime) -> None:
    params = _params(site, hours[0], min(hours[-1] + HOUR, until)) | {
        "hours": hours,
        "source": source,
        "prefix": source + ".",
        "zero": ZERO_BIN,
        "ln_step": math.log(STEP),
    }
    conn.execute(
        "DELETE FROM trend_hourly WHERE site_id = %(site)s AND hour = ANY(%(hours)s) "
        "AND (starts_with(metric, %(prefix)s) OR (metric = '_rows' AND dimension = %(source)s))",
        params,
    )
    conn.execute(
        f"""
        WITH r AS MATERIALIZED (
          SELECT metric, dimension, date_bin('1 hour', at, %(origin)s) AS hour, value, slow
          FROM ({READINGS[source]}) x WHERE date_bin('1 hour', at, %(origin)s) = ANY(%(hours)s)
        ), bins AS (
          SELECT metric, dimension, hour, jsonb_object_agg(bin, n) AS bins FROM (
            SELECT metric, dimension, hour, count(*) AS n,
              CASE WHEN value > 0 THEN floor(ln(value) / %(ln_step)s)::int ELSE %(zero)s END AS bin
            FROM r GROUP BY metric, dimension, hour, bin) b
          GROUP BY metric, dimension, hour
        ), stats AS (
          SELECT metric, dimension, hour, count(*) AS n, sum(value) AS total,
            count(*) FILTER (WHERE slow) AS slow,
            percentile_cont(ARRAY[0.5, 0.95]) WITHIN GROUP (ORDER BY value) AS p
          FROM r GROUP BY metric, dimension, hour
        )
        INSERT INTO trend_hourly (site_id, metric, dimension, hour, count, p50, p95, extra)
        SELECT %(site)s, metric, dimension, hour, n, p[1], p[2],
          jsonb_build_object('sum', total, 'slow', slow, 'bins', bins)
        FROM stats JOIN bins USING (metric, dimension, hour)""",  # noqa: S608 - constant text only
        params,
    )
    # Final once a later collection has passed the hour by an hour, so late readings are still picked up.
    conn.execute(
        f"""
        INSERT INTO trend_hourly (site_id, metric, dimension, hour, count, extra)
        SELECT %(site)s, '_rows', %(source)s, hour, count(*), jsonb_build_object('final',
          hour + interval '2 hours' <= COALESCE((SELECT max(window_end) FROM collections
            WHERE site_id = %(site)s AND source = %(source)s AND status = 'ok'), now()))
        FROM (SELECT date_bin('1 hour', at, %(origin)s) AS hour FROM {TABLES[source]}
          WHERE site_id = %(site)s AND at >= %(start)s AND at < %(end)s) r
        WHERE hour = ANY(%(hours)s) GROUP BY hour""",  # noqa: S608 - constant text only
        params,
    )


def purge(conn: Conn, raw_days: int, hourly_months: int) -> None:
    """Delete raw readings older than `raw_days` whose hour is summarised, and summaries that are too old."""
    before = _floor_hour(datetime.now(UTC) - timedelta(days=raw_days))
    for source, table in TABLES.items():
        query: LiteralString = f"""
          DELETE FROM {table} r USING (
            SELECT x.site_id, x.hour FROM (
              SELECT site_id, date_bin('1 hour', at, %(origin)s) AS hour, count(*) AS n
              FROM {table} WHERE at < %(before)s GROUP BY 1, 2) x
            JOIN trend_hourly t ON t.site_id = x.site_id AND t.metric = '_rows'
              AND t.dimension = %(source)s AND t.hour = x.hour AND t.count >= x.n
          ) done
          WHERE r.site_id = done.site_id AND r.at >= done.hour AND r.at < done.hour + interval '1 hour'
        """  # noqa: S608 - the table name is a constant
        conn.execute(query, {"origin": ORIGIN, "before": before, "source": source})
    conn.execute(
        "DELETE FROM trend_hourly WHERE hour < now() - make_interval(months => %(months)s)",
        {"months": hourly_months},
    )


# Figures -------------------------------------------------------------------


@dataclass
class Stats:
    """One metric for one dimension over the period."""

    count: int = 0
    total: float = 0.0
    slow: int = 0
    p50: float | None = None
    p95: float | None = None
    p99: float | None = None
    points: dict[datetime, dict[str, Any]] = field(default_factory=dict)

    def figures(self) -> dict[str, Any]:
        return {"count": self.count, "p50": _r(self.p50), "p95": _r(self.p95), "p99": _r(self.p99)}


@dataclass
class Figures:
    times: list[datetime]
    stats: dict[tuple[str, str], Stats]

    def one(self, metric: str, dimension: str = "") -> Stats:
        return self.stats.get((metric, dimension)) or Stats()

    def dimensions(self, metric: str, prefix: str) -> list[tuple[str, Stats]]:
        return [
            (dimension[len(prefix) :], stats)
            for (name, dimension), stats in sorted(self.stats.items())
            if name == metric and dimension.startswith(prefix)
        ]

    def series(self, stats: Stats, *names: str) -> dict[str, list[Any]]:
        """One list per name, one entry per time. None where nothing was read; a count is then 0."""
        blank: dict[str, Any] = {}
        rows = [stats.points.get(at, blank) for at in self.times]
        return {n: [_r(r.get(n)) if n != "count" else r.get(n, 0) for r in rows] for n in names}


def _r(value: Any) -> float | None:
    return None if value is None else round(float(value), 1)


def _read_figures(conn: Conn, site: Site, start: datetime, end: datetime, step: timedelta) -> Figures:
    """Exact figures from single readings."""
    params = _params(site, start, end) | {"step": step}
    stats: dict[tuple[str, str], Stats] = {}
    for source in TABLES:
        rows = _all(
            conn,
            f"""
            SELECT metric, dimension, count(*) AS n, sum(value) AS total,
              count(*) FILTER (WHERE slow) AS slow,
              percentile_cont(ARRAY[0.5, 0.95, 0.99]) WITHIN GROUP (ORDER BY value) AS p
            FROM ({READINGS[source]}) x GROUP BY metric, dimension""",  # noqa: S608 - constant text only
            params,
        )
        for r in rows:
            stats[r["metric"], r["dimension"]] = Stats(r["n"], r["total"], r["slow"], *r["p"])
        rows = _all(
            conn,
            f"""
            SELECT metric, dimension, date_bin(%(step)s, at, %(origin)s) AS bucket, count(*) AS count,
              sum(value) AS total, percentile_cont(ARRAY[0.5, 0.95]) WITHIN GROUP (ORDER BY value) AS p
            FROM ({READINGS[source]}) x
            WHERE dimension = '' OR starts_with(dimension, 'probe:')
            GROUP BY metric, dimension, bucket""",  # noqa: S608 - constant text only
            params,
        )
        for r in rows:
            _add_point(stats, r, r["p"][0], r["p"][1])
    first = ORIGIN + (start - ORIGIN) // step * step
    count = math.ceil((end - first) / step)
    return Figures([first + step * i for i in range(count)], stats)


def _add_point(stats: dict[tuple[str, str], Stats], row: dict[str, Any], p50: Any, p95: Any) -> None:
    point = {"count": int(row["count"]), "total": row["total"], "p50": p50, "p95": p95}
    stats[row["metric"], row["dimension"]].points[row["bucket"].astimezone(UTC)] = point


SPLIT: LiteralString = "(metric = 'latency.rtt' AND dimension <> '')"


def _hour_figures(conn: Conn, site: Site, start: datetime, end: datetime, daily: bool) -> Figures:
    """Figures from the hourly summaries. Percentiles are within about 2.5 percent."""
    params: dict[str, Any] = {"site": site.id, "start": start, "end": end, "tz": site.get("timezone")}
    span: LiteralString = "site_id = %(site)s AND hour >= %(start)s AND hour < %(end)s AND metric <> '_rows'"
    stats = _merged(conn, f"{span} AND NOT {SPLIT}", params)
    # Ranking first by the weighted mean only shortens the list; the figures shown are merged properly.
    candidates = _all(
        conn,
        f"""
        SELECT dimension FROM (
          SELECT dimension, row_number() OVER (PARTITION BY split_part(dimension, ':', 1)
            ORDER BY (sum(count) >= {ENOUGH_TO_RANK}) DESC, sum(p95 * count) / sum(count) DESC) AS place
          FROM trend_hourly WHERE {span} AND {SPLIT} GROUP BY dimension) x
        WHERE place <= {WORST * 5}""",  # noqa: S608 - constant text only
        params,
    )
    params["some"] = [r["dimension"] for r in candidates]
    stats |= _merged(conn, f"{span} AND metric = 'latency.rtt' AND dimension = ANY(%(some)s)", params)
    series: LiteralString = f"{span} AND (dimension = '' OR starts_with(dimension, 'probe:'))"
    if not daily:
        for r in _all(
            conn,
            f"SELECT metric, dimension, hour AS bucket, count, (extra->>'sum')::float8 AS total, p50, p95 "  # noqa: S608
            f"FROM trend_hourly WHERE {series}",
            params,
        ):
            _add_point(stats, r, r["p50"], r["p95"])
        hours = math.ceil((end - start) / HOUR)
        return Figures([start + HOUR * i for i in range(hours)], stats)
    _add_days(conn, stats, series, params)
    days = _all(
        conn,
        "SELECT generate_series(date_trunc('day', %(start)s::timestamptz, %(tz)s), "
        "%(end)s::timestamptz - interval '1 second', '1 day', %(tz)s) AS day",
        params,
    )
    return Figures([r["day"].astimezone(UTC) for r in days], stats)


def _merged(conn: Conn, where: LiteralString, params: dict[str, Any]) -> dict[tuple[str, str], Stats]:
    stats: dict[tuple[str, str], Stats] = {}
    for r in _all(
        conn,
        f"SELECT metric, dimension, sum(count)::int AS n, sum((extra->>'sum')::float8) AS total, "  # noqa: S608
        f"sum((extra->>'slow')::int)::int AS slow FROM trend_hourly WHERE {where} GROUP BY 1, 2",
        params,
    ):
        stats[r["metric"], r["dimension"]] = Stats(r["n"], r["total"], r["slow"])
    bins: dict[tuple[str, str], dict[int, int]] = defaultdict(dict)
    for r in _all(
        conn,
        f"SELECT metric, dimension, b.key::int AS bin, sum(b.value::int)::int AS n "  # noqa: S608
        f"FROM trend_hourly, LATERAL jsonb_each_text(extra->'bins') b WHERE {where} GROUP BY 1, 2, 3",
        params,
    ):
        bins[r["metric"], r["dimension"]][r["bin"]] = r["n"]
    for key, found in bins.items():
        one = stats[key]
        one.p50, one.p95, one.p99 = (_from_bins(found, share) for share in (0.5, 0.95, 0.99))
    return stats


def _add_days(
    conn: Conn, stats: dict[tuple[str, str], Stats], where: LiteralString, params: dict[str, Any]
) -> None:
    rows = _all(
        conn,
        f"""
        SELECT metric, dimension, bucket, sum(n)::int AS count, max(total) AS total,
          jsonb_object_agg(bin, n) AS bins
        FROM (
          SELECT metric, dimension, date_trunc('day', hour, %(tz)s) AS bucket, b.key AS bin,
            sum(b.value::int)::int AS n,
            sum(sum((extra->>'sum')::float8 * b.value::int / count))
              OVER (PARTITION BY metric, dimension, date_trunc('day', hour, %(tz)s)) AS total
          FROM trend_hourly, LATERAL jsonb_each_text(extra->'bins') b
          WHERE {where} AND NOT starts_with(metric, 'logons.phase.') GROUP BY 1, 2, 3, 4) x
        GROUP BY 1, 2, 3""",  # noqa: S608 - constant text only
        params,
    )
    for r in rows:
        bins = {int(k): v for k, v in r["bins"].items()}
        _add_point(stats, r, _from_bins(bins, 0.5), _from_bins(bins, 0.95))


def _from_bins(bins: dict[int, int], share: float) -> float:
    rank = share * (sum(bins.values()) - 1) + 1
    seen = 0
    for place in sorted(bins):
        seen += bins[place]
        if seen >= rank:
            break
    return 0.0 if place == ZERO_BIN else STEP ** (place + 0.5)


# Coverage ------------------------------------------------------------------


def _coverage(conn: Conn, site: Site, start: datetime, end: datetime, now: datetime) -> dict[str, Any]:
    """Share of the period each source was collected. The part still in the future does not count."""
    end = max(start, min(end, now))
    set_up = {
        "hosts": bool(site.get("sampled_hosts")),
        "probes": bool(site.get("tcp_targets") or site.get("ping_targets")),
    }
    params = {"site": site.id, "start": start, "end": end}
    rows = _all(
        conn,
        "SELECT every_minutes FROM schedules WHERE site_id = %(site)s AND kind = 'collection' LIMIT 1",
        params,
    )
    every = (rows[0]["every_minutes"] if rows else None) or 5
    # Citrix keeps session metrics for about a day, and a host or probe sample speaks for its moment only.
    params["reach"] = timedelta(minutes=every + 10)
    found: dict[str, list[tuple[datetime, datetime]]] = defaultdict(list)
    for r in _all(
        conn,
        """
        SELECT source, lower(w) AS first, upper(w) AS last FROM (
          SELECT source, unnest(range_agg(tstzrange(first, last)) * tstzmultirange(tstzrange(
            %(start)s, %(end)s))) AS w
          FROM (
            SELECT source, window_end AS last, GREATEST(window_start, window_end - CASE
              WHEN source = 'latency' THEN interval '24 hours'
              WHEN source IN ('hosts', 'probes') THEN %(reach)s ELSE interval '100 years' END) AS first
            FROM collections WHERE site_id = %(site)s AND status = 'ok'
              AND window_end >= %(start)s AND window_start <= %(end)s AND window_end > window_start) c
          GROUP BY source) g ORDER BY 2""",
        params,
    ):
        found[r["source"]].append((r["first"], r["last"]))
    failed = {
        r["source"]: r
        for r in _all(
            conn,
            "SELECT source, count(*) AS n, (array_agg(error ORDER BY id DESC))[1] AS error FROM collections "
            "WHERE site_id = %(site)s AND status = 'failed' AND window_end >= %(start)s "
            "AND window_end <= %(end)s GROUP BY source",
            params,
        )
    }
    sources = {}
    for source in TABLES:
        gaps, percent = _gaps(found[source], start, end)
        sources[source] = {
            "set_up": set_up.get(source, True),
            "percent": percent,
            "gaps": [{"start": a, "end": b} for a, b in gaps],
            "failed": failed[source]["n"] if source in failed else 0,
            "last_error": failed[source]["error"] if source in failed else None,
        }
    lowest = min(s["percent"] for s in sources.values() if s["set_up"])
    minimum = limit(site, "coverage_min_percent")
    return {"percent": lowest, "minimum": minimum, "enough": lowest >= minimum, "sources": sources}


def _gaps(
    windows: list[tuple[datetime, datetime]], start: datetime, end: datetime
) -> tuple[list[tuple[datetime, datetime]], float]:
    gaps, at = [], start
    for first, last in windows:
        if first > at:
            gaps.append((at, first))
        at = max(at, last)
    if at < end:
        gaps.append((at, end))
    missing = sum(((b - a).total_seconds() for a, b in gaps), 0.0)
    whole = (end - start).total_seconds()
    return gaps, 0.0 if whole <= 0 else math.floor(1000 * (1 - missing / whole)) / 10


# Findings ------------------------------------------------------------------


def _direction(points: list[float | None], smallest: float) -> str:
    """How the second half of the period compares with the first. Small changes count as steady."""
    known = [p for p in points if p is not None]
    if len(known) < 6:
        return "unknown"
    half = len(known) // 2
    before, after = median(known[:half]), median(known[-half:])
    if abs(after - before) < max(smallest, 0.2 * before):
        return "steady"
    return "rising" if after > before else "falling"


def _finding(
    status: str, cause: str | None, text: str, reason: str, samples: int, direction: str = "unknown"
) -> dict[str, Any]:
    return {
        "status": status,
        "cause": cause,
        "text": text,
        "reason": reason,
        "samples": samples,
        "direction": direction,
    }


def _too_little(site: Site, source: dict[str, Any], count: int, what: str, direction: str) -> dict | None:
    """The finding when no verdict may be given, or None."""
    text = "Not enough data"
    minimum = limit(site, "coverage_min_percent")
    if source["percent"] < minimum:
        reason = (
            f"Only {source['percent']:g}% of the period was collected. At least {minimum:g}% is needed. "
            f"{_n(count, what)} found."
        )
        return _finding("not_enough_data", None, text, reason, count, direction)
    least = int(limit(site, "slow_samples_min"))
    if count < least:
        reason = f"Only {_n(count, what)} found. At least {least} are needed."
        return _finding("not_enough_data", None, text, reason, count, direction)
    return None


def _n(count: int, what: str) -> str:
    return f"{count:,} {what}{'' if count == 1 else 's'}"


def _network_finding(site: Site, network: dict[str, Any], source: dict[str, Any]) -> dict[str, Any]:
    count, slow, causes = network["count"], network["slow"], network["causes"]
    direction = network["direction"]
    if early := _too_little(site, source, count, "reading", direction):
        return early
    line = limit(site, "rtt_slow_ms")
    least = int(limit(site, "slow_samples_min"))
    if slow < least:
        reason = f"{slow:,} of {_n(count, 'reading')} had a round trip of {line:g} ms or more. "
        if network["p95"] is not None and network["p95"] < line:
            text = "The data suggests round trip times are within the limit"
            return _finding(
                "ok", None, text, f"{reason}95% were within {network['p95']:.0f} ms.", count, direction
            )
        reason += f"At least {least} slow readings are needed to name a cause."
        return _finding("not_enough_data", None, "Not enough data", reason, count, direction)
    known = causes["network"] + causes["host"] + causes["mixed"]
    share = f"{_n(count, 'reading')}, {slow:,} of them slow ({line:g} ms or more)"
    if known < least:
        reason = f"{share}. {causes['unknown']:,} slow readings had no usable network time from Citrix."
        return _finding(
            "unknown", "unknown", "The cause of slow sessions is unknown", reason, count, direction
        )
    cause = next((c for c in ("network", "host") if causes[c] >= DOMINANT * known), "mixed")
    text = {
        "network": "The data suggests the network is the main cause of slow sessions",
        "host": "The data suggests the session hosts, not the network, are the main cause of slow sessions",
        "mixed": "The data suggests slow sessions have more than one cause",
    }[cause]
    reason = (
        f"{share}. Of the {known:,} slow readings with a usable network time, {causes['network']:,} point to "
        f"the network, {causes['host']:,} to the session host and {causes['mixed']:,} to both."
    )
    return _finding("problem", cause, text, reason, count, direction)


def _logon_finding(
    site: Site, logons: dict[str, Any], slowest: dict[str, Any] | None, source: dict[str, Any]
) -> dict[str, Any]:
    count, direction = logons["count"], logons["direction"]
    if early := _too_little(site, source, count, "logon", direction):
        return early
    line = limit(site, "logon_slow_seconds")
    seconds = logons["p95"] / 1000
    reason = (
        f"{_n(count, 'logon')}. 95% finished within {seconds:.1f} seconds; the limit is {line:g} seconds."
    )
    if slowest:
        reason += (
            f" The slowest phase is {slowest['title'].lower()}, {slowest['p95'] / 1000:.1f} seconds at P95."
        )
    if seconds <= line:
        return _finding(
            "ok", None, "The data suggests logon times are within the limit", reason, count, direction
        )
    text = "The data suggests logons are slow"
    if slowest:
        text += f", and {slowest['title'].lower()} takes the longest"
    cause = slowest["phase"] if slowest else None
    return _finding("problem", cause, text, reason, count, direction)


def _host_finding(site: Site, hosts: dict[str, Any], source: dict[str, Any]) -> dict[str, Any]:
    if not source["set_up"]:
        reason = "Add session hosts to sample in the site settings."
        return _finding("not_set_up", None, "No session hosts are sampled", reason, 0)
    disks = {n: hosts["metrics"][n] for n in DISK if n in hosts["metrics"]}
    count = max((d["count"] for d in disks.values()), default=0)
    direction = max(disks.values(), key=lambda d: d["p95"])["direction"] if disks else "unknown"
    if early := _too_little(site, source, count, "disk reading", direction):
        return early
    line = limit(site, "disk_latency_ms")
    slow = [h["host"] for h in hosts["by_host"] if (h["disk_p95"] or 0) > line]
    worst = hosts["by_host"][0]
    reason = (
        f"{_n(count, 'disk reading')}. The slowest host is {worst['host']} at {worst['disk_p95']:g} ms (P95); "
        f"the limit is {line:g} ms."
    )
    if slow:
        text = f"The data suggests disks are slow on {_n(len(slow), 'session host')}"
        return _finding("problem", "disk", text, reason, count, direction)
    return _finding("ok", None, "The data suggests host disks are within the limit", reason, count, direction)


# Sections of the answer ----------------------------------------------------


def _network(figures: Figures) -> dict[str, Any]:
    rtt, network = figures.one("latency.rtt"), figures.one("latency.network")
    average = figures.one("latency.machine_average")
    causes = {c: figures.one(f"latency.cause.{c}") for c in ("network", "host", "mixed", "unknown")}
    lines = figures.series(rtt, "p50", "p95", "count")
    trip = figures.series(network, "p50", "p95")
    return rtt.figures() | {
        "slow": rtt.slow,
        "slow_percent": _r(100 * rtt.slow / rtt.count) if rtt.count else None,
        "latency": network.figures(),
        "causes": {c: s.count for c, s in causes.items()},
        "direction": _direction(lines["p95"], 10),
        "series": {
            "rtt_p50": lines["p50"],
            "rtt_p95": lines["p95"],
            "count": lines["count"],
            "network_p50": trip["p50"],
            "network_p95": trip["p95"],
            "causes": {c: figures.series(s, "count")["count"] for c, s in causes.items()},
        },
        "machine_average": {
            "count": average.count,
            "p50": _r(average.p50),
            "series": figures.series(average, "p50")["p50"],
        },
    }


def _logons(figures: Figures) -> tuple[dict[str, Any], dict[str, Any] | None]:
    total = figures.one("logons.total")
    lines = figures.series(total, "p50", "p95", "count")
    phases = []
    for phase, title in PHASES.items():
        stats = figures.one(f"logons.phase.{phase}")
        phases.append({"phase": phase, "title": title} | stats.figures())
    timed = [p for p in phases if p["count"]]
    answer = total.figures() | {
        "slow": total.slow,
        "slow_percent": _r(100 * total.slow / total.count) if total.count else None,
        "direction": _direction(lines["p95"], 1000),
        "series": lines,
        "phases": phases,
    }
    return answer, max(timed, key=lambda p: p["p95"], default=None)


def _shift_rows(figures: Figures, site: Site) -> list[dict[str, Any]]:
    rows = []
    for window, _, _ in _shifts(site):
        stats = figures.one("logons.total", f"shift:{window}")
        rows.append({"window": window} | stats.figures() | {"slow": stats.slow})
    return rows


def _hosts(figures: Figures) -> dict[str, Any]:
    names = sorted({m.removeprefix("hosts.") for m, _ in figures.stats if m.startswith("hosts.")})
    metrics = {}
    by_host: dict[str, dict[str, Any]] = defaultdict(dict)
    for name in names:
        stats = figures.one(f"hosts.{name}")
        lines = figures.series(stats, "p50", "p95")
        smallest = 2 if name in DISK else 5
        metrics[name] = stats.figures() | {
            "slow": stats.slow,
            "direction": _direction(lines["p95"], smallest),
            "series": lines,
        }
        for host, one in figures.dimensions(f"hosts.{name}", "machine:"):
            by_host[host][name] = one.figures()
    rows = []
    for host, found in by_host.items():
        disk = max((found[n]["p95"] for n in DISK if n in found), default=None)
        rows.append({"host": host, "disk_p95": disk, "metrics": found})
    rows.sort(key=lambda r: (-(r["disk_p95"] if r["disk_p95"] is not None else -1), r["host"]))
    return {"metrics": metrics, "by_host": rows}


def _probes(figures: Figures) -> list[dict[str, Any]]:
    rows = []
    for name, tried in figures.dimensions("probes.attempts", "probe:"):
        source, _, target = name.partition(">")
        failed = figures.one("probes.failures", f"probe:{name}")
        middle, high = (
            figures.one("probes.median", f"probe:{name}"),
            figures.one("probes.p95", f"probe:{name}"),
        )
        lost = [
            None if at not in tried.points else int(failed.points[at]["total"] or 0) for at in figures.times
        ]
        rows.append(
            {
                "source": source,
                "target": target,
                "attempts": int(tried.total),
                "failures": int(failed.total),
                "failure_percent": _r(100 * failed.total / tried.total) if tried.total else None,
                "p50": _r(middle.p50),
                "p95": _r(high.p95),
                "series": {
                    "p50": figures.series(middle, "p50")["p50"],
                    "p95": figures.series(high, "p95")["p95"],
                    "failures": lost,
                },
            }
        )
    return rows


def _failures(figures: Figures) -> dict[str, Any]:
    whole = figures.one("failures.count")
    reasons = [
        {"reason": reason, "count": stats.count}
        for reason, stats in figures.dimensions("failures.count", "reason:")
    ]
    reasons.sort(key=lambda r: (-r["count"], r["reason"]))
    return {
        "count": whole.count,
        "by_reason": reasons,
        "series": figures.series(whole, "count")["count"],
    }


def _worst(figures: Figures, prefix: str) -> list[dict[str, Any]]:
    rows = []
    for name, stats in figures.dimensions("latency.rtt", prefix):
        percent = _r(100 * stats.slow / stats.count)
        rows.append({"name": name} | stats.figures() | {"slow": stats.slow, "slow_percent": percent})
    rows.sort(key=lambda r: (r["count"] < ENOUGH_TO_RANK, -r["p95"], r["name"]))
    return rows[:WORST]


def _by_user(conn: Conn, site: Site, start: datetime, end: datetime) -> list[dict[str, Any]]:
    rows = _all(
        conn,
        """
        SELECT user_hash, count(*) AS n,
          percentile_cont(ARRAY[0.5, 0.95]) WITHIN GROUP (ORDER BY total_ms) AS p
        FROM logons WHERE site_id = %(site)s AND at >= %(start)s AND at < %(end)s
          AND total_ms IS NOT NULL AND user_hash IS NOT NULL
        GROUP BY user_hash ORDER BY p DESC, user_hash""",
        {"site": site.id, "start": start, "end": end},
    )
    rows.sort(key=lambda r: (-r["p"][1], r["user_hash"]))
    return [
        {"user": r["user_hash"][:12], "count": r["n"], "p50": _r(r["p"][0]), "p95": _r(r["p"][1])}
        for r in rows[:WORST]
    ]


def _scatter(conn: Conn, site: Site, start: datetime, end: datetime) -> list[dict[str, Any]]:
    """One reading from each of up to 500 equal parts of the period, so a long period stays quick."""
    rows = _all(
        conn,
        """
        SELECT DISTINCT r.session_key, r.at, r.rtt_ms, r.latency_ms
        FROM generate_series(0, %(points)s - 1) n
        CROSS JOIN LATERAL (
          SELECT session_key, at, rtt_ms, latency_ms FROM session_latency
          WHERE site_id = %(site)s AND at >= %(start)s + n * %(part)s
            AND at < %(start)s + (n + 1) * %(part)s
            AND source = 'session' AND rtt_ms > 0 AND latency_ms > 0 AND latency_ms < %(unusable)s
          ORDER BY at, session_key LIMIT 1) r
        ORDER BY r.at""",
        {
            "points": SCATTER_POINTS,
            "part": (end - start) / SCATTER_POINTS,
            "site": site.id,
            "start": start,
            "unusable": limit(site, "latency_unusable_ms"),
        },
    )
    limits = [
        limit(site, n) for n in ("rtt_slow_ms", "network_slow_ms", "network_fast_ms", "latency_unusable_ms")
    ]
    return [
        {
            "rtt": r["rtt_ms"],
            "network": 2 * r["latency_ms"],
            "cause": classify_session(r["rtt_ms"], r["latency_ms"], *limits),
        }
        for r in rows
    ]


def _figures(conn: Conn, site: Site, start: datetime, end: datetime, detail: str) -> Figures:
    if detail == "readings":
        return _read_figures(conn, site, start, end, timedelta(minutes=15))
    _lock(conn, site)
    now = datetime.now(UTC)
    for source in TABLES:
        _summarise(conn, site, source, _missing_hours(conn, site, source, start, end), max(now, end))
    return _hour_figures(conn, site, start, end, detail == "daily")


def _compare(conn: Conn, site: Site, start: datetime, end: datetime, detail: str, now: datetime) -> dict:
    """The period of the same length just before, laid over the times of the main one."""
    before = start - (end - start)
    figures = _figures(conn, site, before, start, detail)
    network, (logons, _) = _network(figures), _logons(figures)
    return {
        "start": before,
        "end": start,
        "coverage_percent": _coverage(conn, site, before, start, now)["sources"]["latency"]["percent"],
        "network": {k: network[k] for k in ("count", "p50", "p95", "slow_percent", "series")},
        "logons": {k: logons[k] for k in ("count", "p50", "p95", "slow_percent", "series")},
    }


def _change(now: float | None, before: float | None) -> float | None:
    return None if now is None or not before else _r(100 * (now - before) / before)


def _fit(values: Any, length: int) -> Any:
    if isinstance(values, dict):
        return {k: _fit(v, length) for k, v in values.items()}
    return (values + [None] * length)[:length]


def summarize(conn: Conn, site: Site, start: datetime, end: datetime, compare: bool = False) -> dict:
    """Everything the Trends page and the reports show for one site and period.

    `start` and `end` must have a time zone and `start` must be before `end`, else ValueError. All times in
    the answer are aware UTC datetimes; every duration is in milliseconds; a figure that could not be read
    is None, never 0. A "series" is a list with one entry per entry of `times`, None where nothing was read
    (counts are 0 there). Percentile figures P are {"count": int, "p50": float|None, "p95": float|None,
    "p99": float|None}.

    {
      "start", "end": datetime         the period used; whole hours unless detail is "readings"
      "timezone": str                  the site time zone, for showing times
      "detail": "readings"|"hourly"|"daily"   readings: exact, up to 26 hours. hourly: summaries, one point
                                       an hour, up to 92 days. daily: summaries, one point a local day
      "step_seconds": int              900, 3600 or 86400
      "notes": [str]                   plain sentences to show with the charts
      "limits": {name: number}         limits used, by threshold name (rtt_slow_ms, disk_latency_ms, ...)
      "times": [datetime]              start of each point
      "coverage": {
        "percent": float               lowest of the sources that are set up, 0 to 100
        "minimum": float, "enough": bool
        "sources": {"latency"|"logons"|"failures"|"hosts"|"probes": {
          "set_up": bool, "percent": float, "gaps": [{"start": datetime, "end": datetime}],
          "failed": int                collections that failed in the period
          "last_error": str|None}}}
      "network": P (round trip) + {
        "slow": int, "slow_percent": float|None
        "latency": P                   network round trip: Citrix one-way latency doubled
        "causes": {"network"|"host"|"mixed"|"unknown": int}       slow readings by cause
        "direction": "rising"|"falling"|"steady"|"unknown"        second half against first half, P95
        "series": {"rtt_p50", "rtt_p95", "network_p50", "network_p95", "count": series,
          "causes": {cause: series of counts}}
        "machine_average": {"count": int, "p50": float|None, "series": series}
                                       hourly averages per machine from Citrix, from before collection began.
                                       Label them "Machine average". They are in no other figure
        "scatter": [{"rtt": int, "network": int, "cause": str}]   at most 500; [] when not available
        "scatter_note": str|None       why the scatter is empty}
      "logons": P + {"slow": int, "slow_percent": float|None, "direction": as above,
        "series": {"p50", "p95", "count": series},
        "phases": [{"phase": str, "title": str} + P]}             all seven; count 0 means never read
      "slowest_phase": the entry of phases with the highest P95, or None
      "shift_windows": [{"window": "06:30-07:30", "slow": int} + P]   logons, in site local time
      "hosts": {
        "metrics": {name: P + {"slow": int, "direction", "series": {"p50", "p95": series}}}
                                       all hosts together; only metrics that were read. Names are listed in
                                       app.packs.monitor.HOST_METRICS. slow counts disk times over the limit
        "by_host": [{"host": str, "disk_p95": float|None, "metrics": {name: P}}]}   slowest disk first
      "probes": [{"source": str, "target": "host:port" or "host (ping)", "attempts": int, "failures": int,
        "failure_percent": float|None,
        "p50": float|None              median of the medians of each round of attempts
        "p95": float|None              P95 of the P95s of each round
        "series": {"p50", "p95", "failures": series}}]
      "failures": {"count": int, "by_reason": [{"reason": str, "count": int}], "series": series of counts}
      "by_subnet", "by_machine", "by_group": [{"name": str, "slow": int, "slow_percent": float} + P]
                                       ten worst by P95 round trip; names with under 10 readings come last
      "by_user": [{"user": str (keyed hash, 12 characters), "count": int, "p50": float, "p95": float}]
                                       ten slowest by P95 logon time; [] when not available
      "by_user_note": str|None         why by_user is empty
      "findings": {"network"|"logons"|"hosts": FINDING}
      "verdict": FINDING + {"area": "network"|"logons"|"hosts"}   the first problem, else network
      "comparison": None, or when compare is True, the equal period just before: {
        "start", "end": datetime, "coverage_percent": float (latency)
        "network": {"count", "p50", "p95", "slow_percent", "series"}   shaped as in "network" above
        "logons": {"count", "p50", "p95", "slow_percent", "series"}    series line up with `times`
        "change": {"rtt_p95", "logon_p95": float|None}    percent, positive is slower now}
    }
    FINDING = {"status": "ok"|"problem"|"unknown"|"not_enough_data"|"not_set_up",
      "cause": network: "network"|"host"|"mixed"|"unknown"; logons: a phase; hosts: "disk"; else None,
      "text": str, "reason": str, "samples": int, "direction": as above}
    """
    if start.tzinfo is None or end.tzinfo is None or start >= end:
        raise ValueError("The start must be before the end, and both need a time zone")
    now = datetime.now(UTC)
    start, end = start.astimezone(UTC), end.astimezone(UTC)
    ZoneInfo(site.get("timezone"))
    detail = _detail(conn, site, start, end)
    if detail != "readings":
        start = _floor_hour(start)
        end = -((-(end - ORIGIN)) // HOUR) * HOUR + ORIGIN
    figures = _figures(conn, site, start, end, detail)
    coverage = _coverage(conn, site, start, end, now)
    sources = coverage["sources"]
    network, hosts = _network(figures), _hosts(figures)
    logons, slowest = _logons(figures)
    note = _detail_note(conn, site, start, end)
    network["scatter"] = [] if note else _scatter(conn, site, start, end)
    network["scatter_note"] = note
    findings = {
        "network": _network_finding(site, network, sources["latency"]),
        "logons": _logon_finding(site, logons, slowest, sources["logons"]),
        "hosts": _host_finding(site, hosts, sources["hosts"]),
    }
    area = next((a for a, f in findings.items() if f["status"] == "problem"), "network")
    comparison = None
    if compare:
        comparison = _compare(conn, site, start, end, detail, now)
        for part in ("network", "logons"):
            comparison[part]["series"] = _fit(comparison[part]["series"], len(figures.times))
        comparison["change"] = {
            "rtt_p95": _change(network["p95"], comparison["network"]["p95"]),
            "logon_p95": _change(logons["p95"], comparison["logons"]["p95"]),
        }
    return {
        "start": start,
        "end": end,
        "timezone": site.get("timezone"),
        "detail": detail,
        "step_seconds": {"readings": 900, "hourly": 3600, "daily": 86400}[detail],
        "notes": _notes(detail, network, note),
        "limits": {name: limit(site, name) for name in LIMITS},
        "times": figures.times,
        "coverage": coverage,
        "network": network,
        "logons": logons,
        "slowest_phase": slowest,
        "shift_windows": _shift_rows(figures, site),
        "hosts": hosts,
        "probes": _probes(figures),
        "failures": _failures(figures),
        "by_subnet": _worst(figures, "subnet:"),
        "by_machine": _worst(figures, "machine:"),
        "by_group": _worst(figures, "group:"),
        "by_user": [] if note else _by_user(conn, site, start, end),
        "by_user_note": note,
        "findings": findings,
        "verdict": {"area": area} | findings[area],
        "comparison": comparison,
    }


def _purged(conn: Conn, site: Site, start: datetime, end: datetime) -> bool:
    """True when some summarised hour of the period has no readings left."""
    return any(
        _all(
            conn,
            f"""
            SELECT 1 FROM (SELECT hour FROM trend_hourly WHERE site_id = %(site)s AND metric = '_rows'
              AND dimension = %(source)s AND hour >= %(start)s AND hour < %(end)s ORDER BY hour LIMIT 1) h
            WHERE NOT EXISTS (SELECT 1 FROM {TABLES[source]} r WHERE r.site_id = %(site)s
              AND r.at >= h.hour AND r.at < h.hour + interval '1 hour')""",  # noqa: S608 - constant text
            {"site": site.id, "source": source, "start": start, "end": end},
        )
        for source in TABLES
    )


def _detail(conn: Conn, site: Site, start: datetime, end: datetime) -> str:
    if end - start <= timedelta(hours=DETAIL_HOURS) and not _purged(conn, site, start, end):
        return "readings"
    return "hourly" if end - start <= timedelta(days=HOURLY_STEP_DAYS) else "daily"


def _detail_note(conn: Conn, site: Site, start: datetime, end: datetime) -> str | None:
    if end - start > timedelta(days=USER_DAYS, hours=2) or _purged(conn, site, start, end):
        return f"This needs detailed data, which is kept for a limited time. Choose the last {USER_DAYS} days or less."
    return None


def _notes(detail: str, network: dict[str, Any], note: str | None) -> list[str]:
    notes = []
    if detail != "readings":
        notes.append("Figures come from hourly summaries and are accurate to about 2.5%.")
        notes.append("Limits, shift windows and the time zone are those set when each hour was summarised.")
    if network["machine_average"]["count"]:
        notes.append(
            "Machine averages come from Citrix and cover the time before collection began. "
            "They are not part of the percentiles or causes."
        )
    if note:
        notes.append("The slowest users and the scatter chart need detailed data. Choose a shorter period.")
    return notes
