"""What every route needs from the request."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import unquote

from fastapi import Request

from app.db import Database
from app.settings import Settings
from app.vault import Vault


@dataclass(frozen=True)
class Caller:
    client: str
    operator: str | None = None  # stated by the person, not verified


def caller(request: Request) -> Caller:
    raw = unquote(request.headers.get("x-operator", ""))
    name = "".join(c for c in raw if c.isprintable()).strip()[:100]
    return Caller(request.client.host if request.client else "unknown", name or None)


def db(request: Request) -> Database:
    return request.app.state.db


def settings(request: Request) -> Settings:
    return request.app.state.settings


def vault(request: Request) -> Vault:
    return request.app.state.vault
