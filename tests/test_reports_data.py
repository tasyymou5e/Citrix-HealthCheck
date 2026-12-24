"""Made-up runs and trends for the report tests."""

from __future__ import annotations

import math
import random
import uuid
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_server_kit import kit  # noqa: F401

from app import catalog, trends
from app.models import Site

# ruff: noqa: F811, S311

REAL_CHECKS, REAL_PACKS = catalog.checks, catalog.all_packs
USERS = ("CORP\\ann.berg", "CORP\\bo", "dee@corp.example", "CORP\\Øystein")
PEOPLE = ("ann.berg", "corp\\bo", "dee", "øystein", "olga", "zed", "paul")
ROOT = "\\\\files\\profiles"


@pytest.fixture
def real(kit, monkeypatch):
    """The kit with the real checks."""
    monkeypatch.setattr(catalog, "checks", REAL_CHECKS)
    monkeypatch.setattr(catalog, "all_packs", REAL_PACKS)
    return kit


def add_run(kit, rows=(), site=None, kind="onprem", name="Main", status="done", **more):
    """rows: (pack, check, entity, status, text, value). Returns the number of the run."""
    run = uuid.uuid4()
    started = datetime(2026, 11, 3, 6, 0, tzinfo=UTC)
    columns = {
        "id": run,
        "site_id": site,
        "site_name": name,
        "site_kind": kind,
        "packs": sorted({r[0] for r in rows}) or ["site"],
        "trigger": "manual",
        "account": "CORP\\paul",
        "operator": "Olga",
        "client": "10.0.0.7",
        "status": status,
        "started_at": started,
        "finished_at": started + timedelta(minutes=4, seconds=5),
        "thresholds": Jsonb({"cpu_warning_percent": 85, "rtt_slow_ms": 150}),
    } | more
    with psycopg.connect(kit.owner_url) as conn:
        names = ", ".join(columns)
        conn.execute(
            f"INSERT INTO runs ({names}) VALUES ({', '.join(['%s'] * len(columns))})",  # noqa: S608
            list(columns.values()),
        )
        with conn.cursor().copy(
            "COPY results (run_id, pack, check_id, entity, status, text, value) FROM STDIN"
        ) as out:
            for pack, check, entity, state, text, value in rows:
                out.write_row((run, pack, check, entity, state, text, Jsonb(value)))
    return run


def add_profile(kit, run, folder, user, size=5_000_000_000, site=None, flags=(), **more):
    row = {
        "run_id": run,
        "site_id": site,
        "root_path": ROOT,
        "folder": folder,
        "username": user,
        "engine": "FSLogix",
        "size_bytes": size,
        "file_count": None if size is None else 10,
        "last_write": datetime(2026, 11, 1, tzinfo=UTC),
        "flags": list(flags),
    } | more
    kit.sql(
        f"INSERT INTO profiles ({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))})",  # noqa: S608
        *row.values(),
    )


def sample_rows():
    return [
        ("site", "XX-1", "Main", "ok", "Site is reachable", 1),
        ("vda-single", "XX-2", "vda1.corp.example", "error", "Not registered", "Unregistered"),
        ("vda-single", "XX-2", "vda2.corp.example", "warning", "Processor at 91%", 91),
        ("vda-single", "XX-2", "vda3.corp.example", "unknown", "WinRM did not answer", None),
        ("vda-single", "XX-3", "vda1.corp.example", "info", "2 sessions", 2),
        ("vda-single", "XX-3", "vda2.corp.example", "not_applicable", "No GPU", None),
    ]


def add_trends(kit, site_id, days=7, seed=5):
    """Collections, sessions, logons, hosts, probes and failures, slower during the day."""
    pick = random.Random(seed)
    end = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    hours = [end - timedelta(hours=h) for h in range(days * 24, 0, -1)]
    wave = [1 + 0.5 * math.sin((h.hour - 6) / 24 * 2 * math.pi) for h in hours]
    latency, logons, hosts, probes, failures = [], [], [], [], []
    for h, (at, busy) in enumerate(zip(hours, wave, strict=True)):
        for n in range(6):
            user, machine = f"CORP\\user{pick.randrange(12)}", f"rds{n % 3 + 1:02}"
            when = at + timedelta(minutes=9 * n)
            place = {
                "user": user,
                "machine": machine,
                "delivery_group": ("Office", "Radiology")[n % 2],
                "client_address": f"10.4.{n % 3}.9",
            }
            rtt = int(80 * busy * pick.uniform(0.7, 1.9))
            latency.append(
                {"session_key": f"s{h}-{n}", "at": when, "rtt_ms": rtt, "latency_ms": rtt // 5} | place
            )
            phases = {
                "brokering": pick.randint(300, 900),
                "gpo": int(9000 * busy * pick.uniform(0.7, 1.6)),
                "profile_load": int(6000 * busy * pick.uniform(0.7, 1.8)),
            }
            logons.append(
                {"logon_key": f"l{h}-{n}", "at": when, "total_ms": sum(phases.values()) + 9000}
                | {"phases": phases}
                | place
            )
        for n in range(3):
            metrics = {
                "cpu_percent": 45 * busy + n,
                "memory_percent": 70 + n,
                "disk_read_ms": 6 * busy + 3 * n,
                "disk_write_ms": 8 * busy + 3 * n,
                "disk_queue": 0.4 * busy,
            }
            hosts.append({"host": f"rds{n + 1:02}", "at": at, "metrics": metrics})
        probes.append(
            {
                "source": "App server",
                "target": "gw.example:443",
                "at": at,
                "attempts": 5,
                "failures": h % 9 == 0,
            }
            | {"p50_ms": 4 * busy, "p95_ms": 9 * busy}
        )
        if h % 5 == 0:
            failures.append(
                {"failure_key": f"f{h}", "at": at, "reason": "Machine not registered", "machine": "rds01"}
                | {"delivery_group": "Office"}
            )
    found = kit.sql("SELECT * FROM sites WHERE id = %s", site_id)[0]
    site = Site(site_id, found["name"], found["kind"], found["config"], found["thresholds"])
    with psycopg.connect(kit.owner_url, row_factory=psycopg.rows.dict_row) as conn:
        for kind, rows in (
            ("session_latency", latency),
            ("logon", logons),
            ("host_sample", hosts),
            ("probe", [p | {"failures": int(p["failures"])} for p in probes]),
            ("failure", failures),
        ):
            trends.store(conn, site, kind, rows, b"k" * 32)
        conn.execute(
            "INSERT INTO schedules (site_id, kind, every_minutes) VALUES (%s, 'collection', 60)", (site_id,)
        )
        for source in trends.TABLES:
            for at in hours:
                if source == "hosts" and 30 <= hours.index(at) < 40:
                    continue
                conn.execute(
                    "INSERT INTO collections (site_id, source, window_start, window_end, status)"
                    " VALUES (%s, %s, %s, %s, 'ok')",
                    (site_id, source, at, at + timedelta(hours=1)),
                )


def test_the_made_up_data_gives_a_summary(real):
    site = real.site(sampled_hosts=["rds01"], tcp_targets=[{"host": "gw.example", "port": 443}])
    add_trends(real, site, days=2)
    answer = real.client.get("/api/trends", params={"site_id": site})
    assert answer.status_code == 200, answer.text
    assert answer.json()["network"]["count"] > 200
