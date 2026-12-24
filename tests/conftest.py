"""Shared fixtures. `fake_context` runs a collector with no network."""

from __future__ import annotations

import os
import tempfile
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any

import psycopg
import pytest

from app import catalog
from app.context import Context
from app.models import CloudCredential, RemoteError, Secret, Site, WindowsCredential

# Kerberos looks for a domain in DNS otherwise, which costs seconds and leaves this computer.
if "KRB5_CONFIG" not in os.environ:
    _krb5 = Path(tempfile.mkdtemp()) / "krb5.conf"
    _krb5.write_text("[libdefaults]\n  dns_lookup_kdc = false\n  dns_lookup_realm = false\n")
    os.environ["KRB5_CONFIG"] = str(_krb5)


class FakePowerShell:
    """answers[(host, script)] or answers[script]: a list of rows, a RemoteError, or fn(host, params)."""

    def __init__(self, answers: dict[Any, Any]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, str, dict]] = []

    def run(self, host: str, script: str, params: dict | None = None, timeout: int = 60) -> list[dict]:
        self.calls.append((host, script, params or {}))
        answer = self.answers.get((host, script), self.answers.get(script))
        if callable(answer):
            answer = answer(host, params or {})
        if answer is None:
            raise RemoteError("unreachable", "The server did not accept a remote management connection")
        if isinstance(answer, Exception):
            raise answer
        return answer


class ListSink:
    def __init__(self) -> None:
        self.observations = []
        self.records: dict[str, list[dict]] = defaultdict(list)
        self.messages: list[str] = []

    def observation(self, obs) -> None:
        self.observations.append(obs)

    def record(self, kind, data) -> None:
        self.records[kind].append(data)

    def progress(self, text) -> None:
        self.messages.append(text)

    def status(self, check: str, entity: str, thresholds: dict | None = None) -> str:
        found = [o for o in self.observations if o.check == check and o.entity == entity]
        assert len(found) == 1, f"{check} {entity}: {len(found)} observations"
        return catalog.evaluate(found[0], thresholds or {}).status


@pytest.fixture
def fake_context():
    def make(answers: dict | None = None, kind: str = "onprem", thresholds: dict | None = None, **config):
        site = Site(1, "Test", kind, config, thresholds or {})  # type: ignore[arg-type]
        sink = ListSink()
        ctx = Context(
            site,
            sink,
            FakePowerShell(answers or {}),
            WindowsCredential("CORP\\svc", Secret("not-a-real-password")),
            CloudCredential("client", Secret("not-a-real-secret")),
        )
        return ctx, sink

    return make


@pytest.fixture
def database_url():
    """A new, empty database, dropped afterwards. The test database server is throwaway."""
    base = os.environ.get(
        "TEST_DATABASE_URL", "postgresql://postgres:test@citrix-health-testdb:5432/postgres"
    )
    name = f"t_{uuid.uuid4().hex}"
    with psycopg.connect(base, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    yield base.rsplit("/", 1)[0] + "/" + name
    with psycopg.connect(base, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
