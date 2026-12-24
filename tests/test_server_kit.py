"""Fakes shared by the server tests: a small catalogue, a fake WinRM and an app on a real database."""

from __future__ import annotations

import sys
import threading
import time
from dataclasses import dataclass, field
from types import ModuleType, SimpleNamespace
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

import app
from app import catalog, db
from app.main import create_app
from app.models import Check, Pack, RemoteError, Site, Verdict, WindowsCredential
from app.settings import Settings

PASSWORD = "Tr0ub4dor-Zebra"
ROLE = "citrix_health_app"
HEADERS = {"X-Requested-With": "citrix-health"}
ACCOUNT = {"username": "CORP\\svc", "password": PASSWORD}


@dataclass
class Remote:
    """answers[host] is a RemoteError, the rows of a script or missing (works). Remembers who asked for what."""

    answers: dict[str, Any] = field(default_factory=dict)
    calls: list[tuple[str, str]] = field(default_factory=list)
    sites: list[Site] = field(default_factory=list)

    def connect(self, site: Site, credential: WindowsCredential) -> Any:
        self.sites.append(site)

        def run(host: str, script: str, params: Any = None, timeout: int = 60) -> list[dict[str, Any]]:
            self.calls.append((host, script))
            answer = self.answers.get(host)
            if callable(answer):
                answer = answer(script)
            if isinstance(answer, Exception):
                raise answer
            return answer if isinstance(answer, list) else [{"host": host}]

        return SimpleNamespace(run=run)


def refused() -> RemoteError:
    return RemoteError("auth", "The server refused the user name or password")


def gone() -> RemoteError:
    return RemoteError("unreachable", "The server name could not be found")


def _judge(value: Any, limits: dict[str, Any]) -> Verdict:
    return Verdict("warning" if value > limits["t_warn"] else "ok", f"{value} found")


def make_catalog() -> SimpleNamespace:
    """Packs whose collectors a test can replace: kit.collect['one'] = fn(ctx)."""
    both = frozenset({"onprem", "cloud"})
    checks = {
        c.id: c
        for c in (
            Check("T-01", "First", both, _judge, thresholds={"t_warn": 10}),
            Check("T-02", "Second", both, _judge, thresholds={"t_warn": 10}),
            Check("T-03", "Third", both, _judge, thresholds={"t_warn": 10}),
        )
    }
    kit = SimpleNamespace(collect={})

    def collector(name: str, ids: tuple[str, ...]) -> Any:
        def collect(ctx: Any) -> None:
            if name in kit.collect:
                kit.collect[name](ctx)
                return
            for check in ids:
                ctx.observe(check, "srv1", 5)

        return collect

    packs = {
        "one": Pack("one", "One", "First pack", ("T-01", "T-02"), collector("one", ("T-01", "T-02"))),
        "two": Pack("two", "Two", "Second pack", ("T-03",), collector("two", ("T-03",))),
    }
    for name in ("network", "logons", "hosts"):
        packs[name] = Pack(name, name, "Trend pack", (), collector(name, ()))
    kit.checks, kit.packs = checks, packs
    return kit


def replace_module(monkeypatch: pytest.MonkeyPatch, package: Any, name: str, **members: Any) -> ModuleType:
    full = f"{package.__name__}.{name}"
    module = ModuleType(full)
    for key, value in members.items():
        setattr(module, key, value)
    monkeypatch.setitem(sys.modules, full, module)
    monkeypatch.setattr(package, name, module, raising=False)
    return module


class Kit:
    def __init__(self, url: str, settings: Settings, remote: Remote, cat: SimpleNamespace) -> None:
        self.owner_url, self.settings, self.remote, self.catalog = url, settings, remote, cat
        self.trends: list[tuple[str, dict[str, Any]]] = []
        self.sent: list[str] = []
        self.client: TestClient
        self.app: Any

    @property
    def state(self) -> Any:
        return self.app.state

    def sql(self, query: str, *args: Any) -> list[dict[str, Any]]:
        """As the owner, so a test can also see and change what the app may not."""
        with psycopg.connect(self.owner_url, row_factory=dict_row, autocommit=True) as conn:
            cur = conn.execute(query, args)  # type: ignore[arg-type]
            return cur.fetchall() if cur.description else []

    def events(self, name: str) -> list[dict[str, Any]]:
        return self.sql("SELECT * FROM audit WHERE event = %s ORDER BY id", name)

    def site(self, kind: str = "onprem", name: str = "Main", thresholds: Any = None, **config: Any) -> int:
        if kind == "onprem":
            config = {"controllers": ["ddc1", "ddc2"]} | config
        body = {"name": name, "kind": kind, "config": config, "thresholds": thresholds or {}}
        answer = self.client.post("/api/sites", json=body)
        assert answer.status_code == 201, answer.text
        return answer.json()["id"]

    def run(self, site_id: int, packs: tuple[str, ...] = ("one",), **body: Any) -> dict[str, Any]:
        body = {"windows": ACCOUNT} | body
        answer = self.client.post("/api/runs", json={"site_id": site_id, "packs": packs, **body})
        assert answer.status_code == 201, answer.text
        return self.wait(answer.json()["id"])

    def wait(self, run_id: str) -> dict[str, Any]:
        for _ in range(300):
            run = self.client.get(f"/api/runs/{run_id}").json()
            if run["status"] not in ("queued", "running") and not self.state.engine.busy(run["site_id"]):
                return run
            time.sleep(0.03)
        raise AssertionError("The run did not finish")


@pytest.fixture
def kit(database_url: str, tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    db.migrate(database_url, ROLE, None)
    # The role is shared by every test database, so it keeps one password for the whole test server.
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(77)")
        conn.execute(f"ALTER ROLE {ROLE} LOGIN PASSWORD 'app-test'")
    settings = Settings(
        database_url=make_conninfo(database_url, user=ROLE, password="app-test"),
        vault_key=b"v" * 32,
        hash_key=b"h" * 32,
        allowed_hosts=["127.0.0.1", "localhost"],
        anchor_dir=tmp_path / "anchors",
        report_dir=tmp_path / "reports",
        log_dir=tmp_path / "logs",
    )
    remote, cat = Remote(), make_catalog()
    made = Kit(database_url, settings, remote, cat)
    monkeypatch.setattr(catalog, "checks", lambda: cat.checks)
    monkeypatch.setattr(catalog, "all_packs", lambda: cat.packs)
    lock = threading.Lock()

    def store(conn: Any, site: Site, kind: str, rows: list[dict[str, Any]], hash_key: bytes) -> int:
        with lock:
            made.trends.extend((kind, r) for r in rows)
        return len(rows)

    replace_module(
        monkeypatch,
        app,
        "trends",
        store=store,
        rollup=lambda conn, until: made.sent.append("rollup"),
        purge=lambda conn, raw_days, hourly_months: made.sent.append(f"purge {raw_days} {hourly_months}"),
    )

    def demo_collect(ctx: Any, pack: Pack) -> None:
        for check in pack.checks:
            ctx.observe(check, "demo1", 1)
        ctx.record("host_sample", {"host": "demo1"})

    replace_module(
        monkeypatch,
        app,
        "demo",
        collect=demo_collect,
        seed_trends=lambda conn, site, hash_key: made.sent.append("seed"),
    )
    made.app = create_app(settings, start_scheduler=False, connect=remote.connect)
    with TestClient(made.app, base_url="http://127.0.0.1:8090", headers=HEADERS) as client:
        made.client = client
        yield made
