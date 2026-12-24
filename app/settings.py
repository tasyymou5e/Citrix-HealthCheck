"""Start-up configuration (files and environment) and the settings kept in the database."""

from __future__ import annotations

import os
import ssl
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import certifi
import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

VERSION = "1.0.0"
APP_ROLE = "citrix_health_app"
OWNER_ROLE = "citrix_health_owner"
DATABASE_NAME = "citrix_health"

STORED_DEFAULTS: dict[str, dict[str, Any]] = {
    "mail": {
        "enabled": False,
        "host": "",
        "port": 587,
        "tls": "starttls",
        "from": "",
        "to": [],
        "use_password": False,
        "format": "both",
    },
    "syslog": {"enabled": False, "host": "", "port": 514, "protocol": "udp"},
    "retention": {"raw_days": 30, "hourly_months": 13, "run_months": 13},
    "logon_limit": {"tries": 2, "minutes": 60},
    "report": {"logo_png_base64": "", "mask_users": False},
    "logs": {"verbose": True, "keep_days": 14, "max_mb": 200},
}


class ConfigurationError(Exception):
    """The app cannot start as configured. The message never holds a secret."""


@dataclass(frozen=True)
class Settings:
    database_url: str = field(repr=False)
    vault_key: bytes = field(repr=False)
    hash_key: bytes = field(repr=False)
    allowed_hosts: list[str]
    anchor_dir: Path
    report_dir: Path
    log_dir: Path = Path("/data/logs")


def _read(path: Path) -> str:
    try:
        value = path.read_text("ascii").strip()
    except OSError as err:
        raise ConfigurationError(
            f"The secret file {path} cannot be read. Run the init service again."
        ) from err
    if not value:
        raise ConfigurationError(f"The secret file {path} is empty")
    return value


def _key(path: Path) -> bytes:
    try:
        key = bytes.fromhex(_read(path))
    except ValueError as err:
        raise ConfigurationError(f"The key file {path} is damaged") from err
    if len(key) != 32:
        raise ConfigurationError(f"The key file {path} is damaged")
    return key


def check_hosted(url: str, env: Mapping[str, str] = os.environ) -> dict[str, Any]:
    """The parts of a hosted database URL. Refuses anything that is not fully verified TLS."""
    try:
        parts: dict[str, Any] = dict(conninfo_to_dict(url))
    except psycopg.Error:
        raise ConfigurationError("DATABASE_URL is not a valid PostgreSQL address") from None
    if parts.get("password"):
        raise ConfigurationError(
            "Remove the password from DATABASE_URL and store it with: "
            "docker compose run --rm init python tools/init.py hosted-password"
        )
    if parts.get("sslmode") != "verify-full":
        raise ConfigurationError("DATABASE_URL must contain sslmode=verify-full")
    if not parts.get("host") or not parts.get("user") or not parts.get("dbname"):
        raise ConfigurationError("DATABASE_URL must name a user, a server and a database")
    parts.setdefault("sslrootcert", env.get("SSL_CERT_FILE") or certifi.where())
    parts["gssencmode"] = "disable"  # otherwise Kerberos could replace TLS
    return parts


def _secrets(env: Mapping[str, str]) -> Path:
    return Path(env.get("SECRETS_DIR", "/secrets"))


def app_password(env: Mapping[str, str] = os.environ) -> str:
    return _read(_secrets(env) / "app" / "app_password")


def database_url(env: Mapping[str, str] = os.environ, owner: bool = False) -> str:
    secrets = _secrets(env)
    hosted = env.get("DATABASE_URL", "").strip()
    if hosted:
        parts = check_hosted(hosted, env)
        secret = secrets / "owner" / "hosted_password"
    else:
        parts = {"host": "db", "port": 5432, "dbname": DATABASE_NAME, "user": OWNER_ROLE}
        secret = secrets / "owner" / "owner_password"
    if owner:
        parts["password"] = _read(secret)
    else:
        parts |= {"user": APP_ROLE, "password": app_password(env)}
    return make_conninfo(**parts)


def load_settings(env: Mapping[str, str] = os.environ) -> Settings:
    keys = _secrets(env) / "keys"
    hosts = [h.strip().casefold() for h in env.get("ALLOWED_HOSTS", "").split(",") if h.strip()]
    return Settings(
        database_url=database_url(env),
        vault_key=_key(keys / "vault_key"),
        hash_key=_key(keys / "hash_key"),
        allowed_hosts=hosts or ["127.0.0.1", "localhost"],
        anchor_dir=Path(env.get("ANCHOR_DIR", "/data/anchors")),
        report_dir=Path(env.get("REPORT_DIR", "/data/reports")),
        log_dir=log_folder(env),
    )


def log_folder(env: Mapping[str, str] = os.environ) -> Path:
    """Known before the other settings, so that a start that fails is in the log too."""
    return Path(env.get("LOG_DIR", "/data/logs"))


def trust_authorities(env: Mapping[str, str] = os.environ, bundle: Path = Path("/tmp/ca.pem")) -> int:  # noqa: S108
    """Adds the person's own certificate authorities to the public ones. Returns how many files were added."""
    folder = Path(env.get("CA_FOLDER", "/certs"))
    files = sorted(f for f in folder.glob("*") if f.suffix.casefold() in (".pem", ".crt", ".cer"))
    if not files:
        return 0
    texts = [Path(certifi.where()).read_text("utf-8")]
    for file in files:
        try:
            text = file.read_text("ascii")
            ssl.create_default_context(cadata=text)
        except (OSError, ValueError) as err:
            raise ConfigurationError(
                f"{file.name} in the certificate folder is not a PEM certificate"
            ) from err
        texts.append(text)
    bundle.write_text("\n".join(texts), "utf-8")
    os.environ["REQUESTS_CA_BUNDLE"] = os.environ["SSL_CERT_FILE"] = str(bundle)
    return len(files)


def stored(conn: psycopg.Connection[Any]) -> dict[str, dict[str, Any]]:
    """Settings changed in the web page, on top of the defaults."""
    merged = deepcopy(STORED_DEFAULTS)
    for row in conn.execute("SELECT key, value FROM app_settings").fetchall():
        if row["key"] in merged and isinstance(row["value"], dict):
            merged[row["key"]].update(row["value"])
    return merged
