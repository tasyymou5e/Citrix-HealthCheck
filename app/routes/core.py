"""Sites, accounts, runs, schedules, settings and the audit trail."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import os
import re
import socket
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

import psycopg
import requests
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from app import audit, catalog, logs, sites
from app import settings as app_settings
from app.db import Database
from app.models import (
    CONFIG_DEFAULTS,
    TARGET_KEYS,
    CloudCredential,
    Pack,
    RemoteError,
    Secret,
    SignInRefused,
    Site,
    WindowsCredential,
    network_fault,
)
from app.packs.machines_probe import ping
from app.packs.monitor_sources import probe_targets
from app.routes.deps import Caller, caller, db, vault
from app.runs import SAVED, RunConflict, RunEngine, RunRequest, choose_packs, credential, fault, log, needs
from app.settings import Settings
from app.signin import GuardedPowerShell, SignInBlocked, SignInRepeated, SignInUnproven, account_name
from app.vault import Vault

probe_log = logging.getLogger("citrix_health.probe")
router = APIRouter()
CallerDep = Annotated[Caller, Depends(caller)]
DbDep = Annotated[Database, Depends(db)]
VaultDep = Annotated[Vault, Depends(vault)]
KINDS = {"onprem": "Citrix on your own servers", "cloud": "Citrix Cloud", "demo": "Sample data"}


# Request bodies -------------------------------------------------------------
class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


Password = Annotated[SecretStr, Field(min_length=1, max_length=1024)]
Name = Annotated[str, Field(min_length=1, max_length=256)]


class SavedIn(Body):
    saved: Literal[True]


class WindowsIn(Body):
    username: Name
    password: Password


class CloudIn(Body):
    client_id: Name
    client_secret: Password


class AccountIn(Body):
    username: Name
    secret: Password


class SiteIn(Body):
    name: Annotated[str, Field(min_length=1, max_length=100)]
    kind: Literal["onprem", "cloud", "demo"]
    config: dict[str, Any] = {}
    thresholds: dict[str, Any] = {}


class SignInBody(Body):
    windows: WindowsIn | SavedIn | None = None
    cloud: CloudIn | SavedIn | None = None


class RunIn(SignInBody):
    site_id: int
    packs: Annotated[list[Annotated[str, Field(max_length=50)]], Field(min_length=1, max_length=100)]


class ScheduleIn(Body):
    site_id: int
    kind: Literal["collection", "health"]
    packs: Annotated[list[Annotated[str, Field(max_length=50)]], Field(max_length=100)] = []
    every_minutes: Annotated[int, Field(ge=1, le=60)] | None = None
    days: Annotated[list[Annotated[int, Field(ge=0, le=6)]], Field(max_length=7)] = []
    at_time: Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")] | None = None
    send_report: Literal["never", "always", "problems"] = "never"
    enabled: bool = True


def windows_account(given: WindowsIn | SavedIn | None) -> WindowsCredential | Literal["saved"] | None:
    if isinstance(given, WindowsIn):
        name = sites.check_windows_name(given.username)
        return WindowsCredential(name, Secret(given.password.get_secret_value()))
    return SAVED if given else None


def cloud_account(given: CloudIn | SavedIn | None) -> CloudCredential | Literal["saved"] | None:
    if isinstance(given, CloudIn):
        return CloudCredential(_client_id(given.client_id), Secret(given.client_secret.get_secret_value()))
    return SAVED if given else None


def _client_id(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", value.strip()):
        raise sites.Invalid("The Citrix Cloud client ID has characters that do not belong in it")
    return value.strip()


def _engine(request: Request) -> RunEngine:
    return request.app.state.engine


def _audit(
    conn: psycopg.Connection[Any],
    who: Caller,
    event: str,
    detail: dict[str, Any],
    site_id: int | None = None,
    account: str | None = None,
) -> None:
    audit.record(
        conn,
        event,
        client=who.client,
        operator=who.operator,
        account=account,
        site_id=site_id,
        detail=detail,
    )


# What the page needs to draw its forms ---------------------------------------
def _pack(pack: Pack, checks: list[Any]) -> dict[str, Any]:
    return {
        "id": pack.id,
        "title": pack.title,
        "description": pack.description,
        "checks": [c.id for c in checks],
        "needs_windows": pack.needs_windows,
        "has_cloud": pack.collect_cloud is not None,
        "needs_pvs": pack.needs_pvs,
    }


@router.get("/api/meta")
def meta() -> dict[str, Any]:
    known = catalog.checks()
    return {
        "version": app_settings.VERSION,
        "kinds": KINDS,
        "config": [
            {"name": name, "default": default, "is_target": name in TARGET_KEYS}
            for name, default in CONFIG_DEFAULTS.items()
        ],
        "packs": [_pack(p, [known[c] for c in p.checks]) for p in catalog.all_packs().values()],
        "checks": [
            {
                "id": c.id,
                "title": c.title,
                "kinds": sorted(c.kinds),
                "unit": c.unit,
                "thresholds": c.thresholds,
                "needs_pvs": c.needs_pvs,
            }
            for c in known.values()
        ],
        "settings_defaults": app_settings.STORED_DEFAULTS,
    }


# Sites ------------------------------------------------------------------------
def _site(conn: psycopg.Connection[Any], site: Site) -> dict[str, Any]:
    return sites.as_dict(site) | {"accounts": sites.accounts(conn, site)}


@router.get("/api/sites")
def list_sites(database: DbDep) -> list[dict[str, Any]]:
    with database.connection() as conn:
        rows = conn.execute("SELECT * FROM sites ORDER BY lower(name)").fetchall()
        return [_site(conn, sites.to_site(r)) for r in rows]


def _site_values(body: SiteIn) -> tuple[str, dict[str, Any], dict[str, Any]]:
    name = body.name.strip()
    if not name or not name.isprintable():
        raise sites.Invalid("Enter a name for the site")
    return name, sites.check_config(body.config), sites.check_thresholds(body.thresholds)


@router.post("/api/sites", status_code=201)
def add_site(body: SiteIn, request: Request, who: CallerDep, database: DbDep) -> dict[str, Any]:
    name, config, thresholds = _site_values(body)
    with database.connection() as conn:
        row = conn.execute(
            "INSERT INTO sites (name, kind, config, thresholds) VALUES (%s, %s, %s, %s)"
            " ON CONFLICT (name) DO NOTHING RETURNING *",
            (name, body.kind, Jsonb(config), Jsonb(thresholds)),
        ).fetchone()
        if not row:
            raise sites.Invalid("Another site already has that name")
        site = sites.to_site(row)
        if site.kind == "demo":
            from app import demo

            demo.seed_trends(conn, site, request.app.state.settings.hash_key)
        detail = {"name": name, "kind": body.kind, "settings": config, "limits": _pairs({}, thresholds)}
        _audit(conn, who, "site.created", detail, site.id)
        return _site(conn, site)


def _pairs(old: dict[str, Any], new: dict[str, Any]) -> list[dict[str, Any]]:
    names = sorted(set(old) | set(new))
    return [{"setting": n, "old": old.get(n), "new": new.get(n)} for n in names if old.get(n) != new.get(n)]


@router.get("/api/sites/{site_id}")
def get_site(site_id: int, database: DbDep) -> dict[str, Any]:
    with database.connection() as conn:
        return _site(conn, sites.load(conn, site_id))


@router.put("/api/sites/{site_id}")
def change_site(site_id: int, body: SiteIn, who: CallerDep, database: DbDep) -> dict[str, Any]:
    name, config, thresholds = _site_values(body)
    with database.connection() as conn:
        old = sites.load(conn, site_id)
        if body.kind != old.kind:
            raise sites.Invalid("The kind of a site cannot be changed. Add a new site instead.")
        if conn.execute("SELECT 1 FROM sites WHERE name = %s AND id <> %s", (name, site_id)).fetchone():
            raise sites.Invalid("Another site already has that name")
        row = conn.execute(
            "UPDATE sites SET name = %s, config = %s, thresholds = %s WHERE id = %s RETURNING *",
            (name, Jsonb(config), Jsonb(thresholds), site_id),
        ).fetchone()
        if not row:
            raise sites.NotFound("That site does not exist")
        new = sites.to_site(row)
        before = {k: old.get(k) for k in CONFIG_DEFAULTS}
        detail = {
            "name": {"old": old.name, "new": name},
            "settings": _pairs(before, config),
            "limits": _pairs(old.thresholds, thresholds),
            "accounts_need_entry_again": sites.fingerprint(old) != sites.fingerprint(new),
        }
        _audit(conn, who, "site.changed", detail, site_id)
        return _site(conn, new)


@router.delete("/api/sites/{site_id}", status_code=204)
def delete_site(site_id: int, request: Request, who: CallerDep, database: DbDep) -> None:
    with database.connection() as conn:
        site = sites.load(conn, site_id)
        # A clean-up holds this row while it starts, so it either shows as busy here or finds the site gone.
        conn.execute("SELECT 1 FROM sites WHERE id = %s FOR UPDATE", (site_id,))
        if _engine(request).busy(site_id):
            raise RunConflict(
                "This site has a run. Wait for it to finish or cancel it, then delete the site."
            )
        if request.app.state.cleaner.busy(site_id):
            raise RunConflict(
                "This site has a clean-up at work. Wait for it to finish or cancel it, then delete the site."
            )
        conn.execute("DELETE FROM sites WHERE id = %s", (site_id,))
        _audit(conn, who, "site.deleted", {"name": site.name, "kind": site.kind}, site_id)


@router.get("/api/sites/{site_id}/packs")
def site_packs(site_id: int, database: DbDep) -> list[dict[str, Any]]:
    with database.connection() as conn:
        site = sites.load(conn, site_id)
    found = []
    for pack in catalog.packs_for(site):
        need_windows, need_cloud = needs(site, [pack])
        shown = _pack(pack, catalog.checks_for(pack, site))
        found.append(shown | {"windows_required": need_windows, "cloud_required": need_cloud})
    return found


# Accounts -----------------------------------------------------------------------
@router.get("/api/sites/{site_id}/accounts")
def site_accounts(site_id: int, database: DbDep) -> list[dict[str, Any]]:
    with database.connection() as conn:
        return sites.accounts(conn, sites.load(conn, site_id))


@router.put("/api/sites/{site_id}/accounts/{kind}")
def save_account(
    site_id: int,
    kind: Literal["windows", "cloud"],
    body: AccountIn,
    who: CallerDep,
    database: DbDep,
    safe: VaultDep,
) -> list[dict[str, Any]]:
    name = sites.check_windows_name(body.username) if kind == "windows" else _client_id(body.username)
    with database.connection() as conn:
        site = sites.load(conn, site_id)
        if site.kind == "demo":
            raise sites.Invalid("A sample data site does not use an account")
        if site.kind == "onprem" and kind == "cloud":
            raise sites.Invalid("This site does not use Citrix Cloud")
        sites.save_account(conn, safe, site, kind, name, Secret(body.secret.get_secret_value()))
        _audit(conn, who, "account.saved", {"kind": kind}, site_id, name)
        return sites.accounts(conn, site)


@router.delete("/api/sites/{site_id}/accounts/{kind}", status_code=204)
def delete_account(site_id: int, kind: Literal["windows", "cloud"], who: CallerDep, database: DbDep) -> None:
    with database.connection() as conn:
        row = conn.execute(
            "DELETE FROM accounts WHERE site_id = %s AND kind = %s RETURNING username", (site_id, kind)
        ).fetchone()
        if not row:
            raise sites.NotFound("No such account is saved for this site")
        _audit(conn, who, "account.deleted", {"kind": kind}, site_id, row["username"])


# Connection test ------------------------------------------------------------------
NO_NAME = "The server name could not be found"
TEST_SECONDS = 90  # no further server is asked after this
ADDRESSES_AT_ONCE = 5  # that one Windows PC tests in one call
WINDOWS_WAYS = {"winrm": "Remote management (WinRM)", "smb": "File share (SMB)"}
ONLY_SAVED = "The saved {} is only sent to the servers that are saved. Enter its password here, or save the changes first."
Row = dict[str, Any]
Say = Literal["windows", "cloud"] | None


class SiteTestIn(SignInBody):
    """A site as it stands in the form. `site_id` names the saved site that is being changed."""

    site_id: int | None = None
    name: Annotated[str, Field(max_length=100)] = ""
    kind: Literal["onprem", "cloud", "demo"]
    config: dict[str, Any] = {}


class AccountTestIn(Body):
    windows: WindowsIn
    site_id: int | None = None
    server: Annotated[str, Field(max_length=253)] | None = None


class _TimeUp(Exception):
    """The test took too long, so no further server is asked."""

    def __init__(self) -> None:
        super().__init__(f"Not tried: the test stopped after {TEST_SECONDS} seconds")


def _outcome(
    target: str,
    how: str,
    ok: bool,
    message: str,
    error: str | None = None,
    *,
    code: str | None = None,
    tried: bool = True,
    account: Say = None,
    until: datetime | None = None,
) -> Row:
    """One line of the answer. `code` is stable, so the page need not read the message."""
    level = logging.DEBUG if ok else logging.WARNING
    text = f"Connection test of {target}: {message}"
    logs.note(probe_log, level, text, target=target, method=how, error=error)
    return {
        "target": target,
        "how": how,
        "ok": ok,
        "message": message,
        "code": code,
        "tried": tried,
        "account": account,
        "until": until.isoformat() if until else None,
    }


def _code(err: BaseException | None) -> str:
    """Why it failed, in a word that stays the same when a message is reworded."""
    if isinstance(err, SignInBlocked):
        return "blocked"
    if isinstance(err, SignInRefused):
        return "password"
    if isinstance(err, _TimeUp):
        return "time"
    if isinstance(err, SignInUnproven):
        return _code(err.__cause__)
    if not isinstance(err, RemoteError):
        return "failed"
    if err.kind == "auth":
        return "server_refused"
    if err.kind == "denied":
        from app.connect.smb import NOT_FOUND

        return "share" if str(err) == NOT_FOUND else "denied"
    if err.kind == "unreachable":
        from app.connect.smb import NO_DOMAIN_ANSWER

        if str(err) == NO_DOMAIN_ANSWER:
            return "no_domain"
        fault_name = network_fault(err)
        return "closed" if fault_name == "refused" else fault_name or "unreachable"
    return err.kind


def _failed(target: str, how: str, err: Exception, account: Say = None) -> Row:
    if isinstance(err, (RemoteError, SignInBlocked, SignInRefused, SignInUnproven, _TimeUp)):
        code = _code(err)
        repeated = isinstance(err, SignInRepeated)
        if code == "password" and err.__cause__ is None and not repeated:
            return _not_asked(target, how, err)  # another server's refusal stopped this one
        kind = network_fault(err) or err.kind if isinstance(err, RemoteError) else None
        tried = code not in ("blocked", "time") and not repeated
        until = err.until if isinstance(err, SignInBlocked) else None
        return _outcome(
            target, how, False, str(err), kind, code=code, tried=tried, account=account, until=until
        )
    log.error("Testing %s failed: %s", how, fault(err))
    return _outcome(
        target, how, False, f"The test failed ({type(err).__name__})", code="failed", account=account
    )


def _try(
    target: str, how: str, action: Callable[[], Any], check: Callable[[], None], account: Say = None
) -> Row:
    try:
        check()
        action()
    except Exception as err:  # noqa: BLE001 - one odd target must not hide the others
        return _failed(target, how, err, account)
    return _outcome(target, how, True, "Connected", account=account)


def _tcp(host: str, port: int) -> None:
    try:
        socket.create_connection((host, port), timeout=5).close()
    except TimeoutError as err:
        raise RemoteError("timeout", "No answer within 5 seconds") from err
    except socket.gaierror as err:
        raise RemoteError("unreachable", NO_NAME) from err
    except OSError as err:
        raise RemoteError("unreachable", "The connection was not accepted") from err


def _web(url: str, verify: bool) -> None:
    """Any HTTP answer proves the address works. Nothing is signed in and no redirect is followed."""
    session = requests.Session()
    session.trust_env = False
    # Without the environment the library leaves out the certificates that the operator added.
    trust = (os.environ.get("REQUESTS_CA_BUNDLE") or True) if verify else False
    try:
        session.get(url, timeout=10, verify=trust, allow_redirects=False, stream=True).close()
    except requests.exceptions.SSLError as err:
        raise RemoteError("unreachable", "The server's TLS certificate is not trusted") from err
    except requests.exceptions.Timeout as err:
        raise RemoteError("timeout", "No answer within 10 seconds") from err
    except requests.exceptions.RequestException as err:
        text = NO_NAME if network_fault(err) == "name" else "The address did not answer"
        raise RemoteError("unreachable", text) from err


def _time_limit() -> Callable[[], None]:
    ends = time.monotonic() + TEST_SECONDS

    def check() -> None:
        if time.monotonic() > ends:
            raise _TimeUp

    return check


def _first_said(
    targets: list[tuple[Literal["winrm", "smb"], str]],
    said: dict[str, RemoteError | None],
    stopped: Exception | None,
) -> list[Row]:
    """A line for each server that was asked while the account was proved on one."""
    found = []
    for how, target in targets:
        if target not in said:
            continue
        err = said[target]
        if err is None:
            found.append(_outcome(target, WINDOWS_WAYS[how], True, "Connected", account="windows"))
            continue
        row = _failed(target, WINDOWS_WAYS[how], err, "windows")
        if err.kind == "auth" and isinstance(stopped, SignInRefused):
            from app.connect.smb import ACCOUNT_STATES

            # The account itself is refused, not only by this server.
            row["code"] = "account" if str(err) in ACCOUNT_STATES else "password"
        found.append(row)
    return found


def _not_asked(target: str, how: str, err: Exception) -> Row:
    until = err.until if isinstance(err, SignInBlocked) else None
    code = _code(err) if isinstance(err, (SignInBlocked, _TimeUp)) else "skipped"
    text = str(err) if isinstance(err, _TimeUp) else f"Not tried. {err}"
    return _outcome(target, how, False, text, code=code, tried=False, account="windows", until=until)


def _stopped(
    targets: list[tuple[Literal["winrm", "smb"], str]], said: dict[str, RemoteError | None], err: Exception
) -> list[Row]:
    """A line for each server when the account could not be proved on one."""
    if isinstance(err, (psycopg.OperationalError, psycopg.InterfaceError)):
        raise err
    known = isinstance(err, (SignInBlocked, SignInRefused, SignInUnproven, _TimeUp))
    rows = _first_said(targets, said, err)
    rest = [(how, target) for how, target in targets if target not in said]
    if rest and not known:
        # A fault of the app. The password is not proved, so no other server gets it.
        how, target = rest.pop(0)
        rows.append(_failed(target, WINDOWS_WAYS[how], err, "windows"))
        err = SignInUnproven(f"The test of {target} failed, so the password could not be checked.")
    rows += [_not_asked(target, WINDOWS_WAYS[how], err) for how, target in rest]
    if isinstance(err, SignInRepeated) and rows:
        rows[0]["code"] = "password"
    return rows


def _test_windows(
    engine: RunEngine, site: Site, account: Any, who: Caller, check: Callable[[], None]
) -> tuple[list[Row], list[Callable[[], Row]], GuardedPowerShell | None]:
    """What is known after the account was proved on one server, the servers still to ask, and the way to
    run more on servers that accepted the account."""
    targets = sites.sign_in_targets(site)
    if account is None:
        text = "Not tried: enter a Windows account"
        return (
            [
                _outcome(t, WINDOWS_WAYS[how], False, text, code="no_account", tried=False, account="windows")
                for how, t in targets
            ],
            [],
            None,
        )
    if not targets:
        text = "Not tried: this site has no server to sign in to"
        row = _outcome(
            account_name(account),
            "Windows account",
            False,
            text,
            code="no_server",
            tried=False,
            account="windows",
        )
        return [row], [], None
    said: dict[str, RemoteError | None] = {}
    try:
        guard = engine.sign_in.windows(site, account, who, check, said)
    except Exception as err:  # noqa: BLE001 - one odd server must not hide the others
        return _stopped(targets, said, err), [], None

    def share(path: str) -> None:
        from app.connect.smb import SmbShare

        guard.also(path, lambda: SmbShare(account).check(path))

    def one(how: str, target: str) -> Row:
        action = (lambda: guard.run(target, "whoami", {}, 30)) if how == "winrm" else (lambda: share(target))
        return _try(target, WINDOWS_WAYS[how], action, check, "windows")

    asked = _first_said(targets, dict(said), None)
    done = {row["target"] for row in asked}
    jobs = [lambda h=how, t=target: one(h, t) for how, target in targets if target not in done]
    return asked, jobs, guard


def _test_from(
    source: str, targets: list[dict[str, Any]], guard: GuardedPowerShell, check: Callable[[], None]
) -> list[Row]:
    """The addresses as one of the site's Windows PCs reaches them."""
    names = {_address(t): t for t in targets}
    params = {
        "targets": [{"key": name, "host": t["host"], "port": t["port"]} for name, t in names.items()],
        "attempts": 2,
        "timeout_ms": 2000,
    }
    try:
        check()
        rows = {row.get("key"): row for row in guard.run(source, "tcp_probe", params, 30 + 5 * len(names))}
    except Exception as err:  # noqa: BLE001 - as in _try
        if isinstance(err, _TimeUp):
            return _not_from(source, targets, "time", str(err))
        row = _failed(source, "Test of the addresses", err, "windows")
        rest = _not_from(source, targets, "skipped", f"Not tried. {source}: {row['message']}")
        return [row, *rest] if row["code"] == "password" else rest  # the account itself was refused just now

    def one(name: str, target: dict[str, Any]) -> Row:
        row = rows.get(name, {})
        times = (row.get("value") or {}).get("times") or []

        def answered() -> None:
            if any(time is not None for time in times):
                return
            if times:
                raise RemoteError("unreachable", f"No answer to {source}")
            raise RemoteError("script", str(row.get("error") or "The PC gave no result"))

        said = _try(_from(source, target), _way(target), answered, lambda: None)
        if NO_NAME_THERE in said["message"]:
            said["code"] = "name"
        return said

    return [one(name, target) for name, target in names.items()]


NO_NAME_THERE = "could not be found"  # the words of app/remote/tcp_probe.ps1


def _way(target: dict[str, Any]) -> str:
    return "TCP" if target["port"] else "Ping"


def _address(target: dict[str, Any]) -> str:
    return f"{target['host']}:{target['port']}" if target["port"] else target["host"]


def _from(source: str, target: dict[str, Any]) -> str:
    return f"{_address(target)} from {source}"


def _not_from(source: str, targets: list[dict[str, Any]], code: str, text: str) -> list[Row]:
    return [_outcome(_from(source, t), _way(t), False, text, code=code, tried=False) for t in targets]


@router.post("/api/sites/{site_id}/test")
def test_site(
    site_id: int, body: SignInBody, request: Request, who: CallerDep, database: DbDep, safe: VaultDep
) -> list[Row]:
    given_windows, given_cloud = windows_account(body.windows), cloud_account(body.cloud)
    with database.connection() as conn:
        site = sites.load(conn, site_id)
        if site.kind == "demo":
            return [_outcome("Sample data", "None", True, "Sample data needs no connection")]
        windows = credential(conn, safe, site, "windows", given_windows)
        cloud = credential(conn, safe, site, "cloud", given_cloud) if site.kind == "cloud" else None
    return _audited_test(request, site, windows, cloud, who, database)


@router.post("/api/sites/test")
def test_typed_site(
    body: SiteTestIn, request: Request, who: CallerDep, database: DbDep, safe: VaultDep
) -> list[Row]:
    """Tests a site as it is typed in the form. Nothing is saved."""
    given_windows, given_cloud = windows_account(body.windows), cloud_account(body.cloud)
    if body.kind == "demo":
        raise sites.Invalid("Sample data needs no account and no servers, so there is nothing to test")
    name = body.name.strip()
    if not name.isprintable():
        raise sites.Invalid("Enter a name for the site")
    config = sites.check_config(body.config)
    if body.kind == "cloud" and not config["cloud_customer_id"]:
        raise sites.Invalid("cloud_customer_id: enter the customer ID")
    site = Site(body.site_id, name, body.kind, config, {})
    with database.connection() as conn:
        saved = sites.load(conn, body.site_id) if body.site_id is not None else None
        same = saved is not None and sites.fingerprint(saved) == sites.fingerprint(site)
        for given, what in ((given_windows, "account"), (given_cloud, "API client")):
            # A saved password never goes to a server that somebody only typed.
            if given == SAVED and not same:
                raise sites.AccountUnavailable(ONLY_SAVED.format(what))
        windows = credential(conn, safe, site, "windows", given_windows)
        cloud = credential(conn, safe, site, "cloud", given_cloud) if site.kind == "cloud" else None
    return _audited_test(request, site, windows, cloud, who, database, typed=not same)


@router.post("/api/account/test")
def test_account(body: AccountTestIn, request: Request, who: CallerDep, database: DbDep) -> list[Row]:
    """Tries a typed Windows account on one server: the first of a site that answers, or the one named."""
    account = windows_account(body.windows)
    if (body.site_id is None) == (body.server is None):
        raise sites.Invalid("Choose one site or enter one server to test the account on")
    if body.server is None:
        with database.connection() as conn:
            site = sites.load(conn, body.site_id)
        if site.kind == "demo":
            raise sites.Invalid("Sample data has no server to test the account on")
        targets = sites.sign_in_targets(site)
        if not targets:
            raise sites.Invalid(
                "This site has no server to test the account on. Choose another site or server."
            )
    else:
        config = sites.check_config({"controllers": [body.server]})
        site = Site(None, "", "onprem", config, {})
        targets = sites.sign_in_targets(site)
    name = account_name(account)
    detail = {"name": site.name} if site.id is not None else {"server": targets[0][1]}
    with database.connection() as conn:
        _audit(conn, who, "account.tested", detail, site.id, name)
    said: dict[str, RemoteError | None] = {}
    with logs.about(site):
        try:
            _engine(request).sign_in.windows(site, account, who, _time_limit(), said)
            found = _first_said(targets, said, None)
        except Exception as err:  # noqa: BLE001 - a fault too is an answer, and is recorded
            found = _stopped(targets, said, err)
            # One server is enough here, so those that were never meant to be asked are left out.
            asked = [row for row in found if row["tried"]]
            found = asked + found[len(asked) :][:1] if isinstance(err, _TimeUp) else asked or found[:1]
        _test_finished(
            database, who, "account.test_result", "Account test finished", found, detail, site, name
        )
    return found


def _test_finished(
    database: Database,
    who: Caller,
    event: str,
    text: str,
    found: list[Row],
    detail: dict[str, Any],
    site: Site,
    account: str | None,
) -> None:
    failed = sum(1 for one in found if one["tried"] and not one["ok"])
    skipped = sum(1 for one in found if not one["tried"])
    outcome = "Everything answered" if found and not failed and not skipped else "Not everything worked"
    level = logging.WARNING if failed or skipped else logging.INFO
    logs.note(log, level, text, tried=len(found) - skipped, failed=failed, not_tried=skipped)
    reasons = sorted({one["code"] for one in found if one["code"]})
    counts = {"outcome": outcome, "tested": len(found) - skipped, "failed": failed, "not_tried": skipped}
    with database.connection() as conn:
        _audit(conn, who, event, detail | counts | {"reasons": reasons}, site.id, account)


def _audited_test(
    request: Request,
    site: Site,
    windows: Any,
    cloud: Any,
    who: Caller,
    database: Database,
    typed: bool = False,
) -> list[Row]:
    """The entry is written first: a test that cannot be recorded is not done."""
    names = " and ".join(account_name(c) for c in (windows, cloud) if c) or None
    detail: dict[str, Any] = {"name": site.name}
    if typed:
        detail["settings"] = "As typed in the form, not saved"
    with database.connection() as conn:
        _audit(conn, who, "site.tested", detail, site.id, names)
    with logs.about(site):
        found = _test_connections(_engine(request), site, windows, cloud, who)
        _test_finished(
            database, who, "site.test_result", "Connection test finished", found, detail, site, names
        )
    return found


def _test_connections(engine: RunEngine, site: Site, windows: Any, cloud: Any, who: Caller) -> list[Row]:
    check = _time_limit()
    found, jobs, guard = _test_windows(engine, site, windows, who, check)
    if site.kind == "cloud":
        if cloud:

            def sign_in() -> None:
                engine.sign_in.cloud(site, cloud, who, check)

            jobs.append(lambda: _try("Citrix Cloud", "HTTPS", sign_in, check, "cloud"))
        else:
            text = "Not tried: enter the API client"
            found.append(
                _outcome(
                    "Citrix Cloud", "HTTPS", False, text, code="no_account", tried=False, account="cloud"
                )
            )
    if url := site.get("monitor_url"):
        jobs.append(lambda: _try(url, "Web address", lambda: _web(url, site.get("verify_tls")), check))
    addresses, sources = probe_targets(site), dict.fromkeys(site.get("probe_sources"))
    for target in [] if sources else addresses:
        host, port = target["host"], target["port"]
        if port:
            jobs.append(lambda h=host, p=port: _try(f"{h}:{p}", "TCP", lambda: _tcp(h, p), check))
        else:
            jobs.append(lambda h=host: _try(h, "Ping", lambda: ping(h), check))
    found += _together(jobs)
    if not (sources and addresses):
        return found
    # The addresses are read from these PCs later, so they are tested from there too.
    ready = {row["target"].casefold() for row in found if row["ok"]}
    asks: list[Callable[[], list[Row]]] = []
    for source in sources:
        if guard and source.casefold() in ready:
            # In parts, so that many silent addresses cannot outlast the time limit by much.
            for start in range(0, len(addresses), ADDRESSES_AT_ONCE):
                part = addresses[start : start + ADDRESSES_AT_ONCE]
                asks.append(lambda s=source, p=part: _test_from(s, p, guard, check))
        else:
            code, why = "skipped", f"{source} could not be used"
            if windows is None:
                code, why = "no_account", "that needs a Windows account"
            text = f"Not tried: this address is tested from {source}, and {why}"
            found += _not_from(source, addresses, code, text)
    return found + [row for rows in _together(asks) for row in rows]


def _together[T](jobs: list[Callable[[], T]]) -> list[T]:
    if not jobs:
        return []
    with ThreadPoolExecutor(max_workers=8) as pool:
        started = [pool.submit(logs.carry(job)) for job in jobs]
        return [job.result() for job in started]


# Runs -----------------------------------------------------------------------------
@router.post("/api/runs", status_code=201)
def start_run(body: RunIn, request: Request, who: CallerDep) -> dict[str, Any]:
    wanted = RunRequest(
        body.site_id, tuple(body.packs), windows_account(body.windows), cloud_account(body.cloud), who
    )

    def after(run_id: uuid.UUID, _status: str) -> None:
        request.app.state.scheduler.after_manual(run_id, body.site_id, who)

    return {"id": _engine(request).start(wanted, after)}


@router.get("/api/runs")
def list_runs(
    database: DbDep, site_id: int | None = None, limit: Annotated[int, Query(ge=1, le=500)] = 50
) -> list[dict[str, Any]]:
    with database.connection() as conn:
        rows = conn.execute(
            "SELECT r.id, r.site_id, r.site_name, r.site_kind, r.packs, r.trigger, r.account, r.operator,"
            " r.status, r.message, r.started_at, r.finished_at, r.excluded_count,"
            " coalesce((SELECT jsonb_object_agg(status, n) FROM"
            " (SELECT status, count(*) AS n FROM results WHERE run_id = r.id GROUP BY status) c), '{}') AS counts"
            " FROM runs r WHERE (%(site)s::int IS NULL OR r.site_id = %(site)s)"
            " ORDER BY r.started_at DESC LIMIT %(limit)s",
            {"site": site_id, "limit": limit},
        ).fetchall()
    return rows


def _run_row(conn: psycopg.Connection[Any], run_id: uuid.UUID) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM runs WHERE id = %s", (run_id,)).fetchone()
    if not row:
        raise sites.NotFound("That run does not exist")
    return row


@router.get("/api/runs/{run_id}")
def get_run(run_id: uuid.UUID, database: DbDep) -> dict[str, Any]:
    with database.connection() as conn:
        run = _run_row(conn, run_id)
        rows = conn.execute(
            "SELECT pack, check_id, entity, value, status, text FROM results WHERE run_id = %s"
            " ORDER BY check_id, entity",
            (run_id,),
        ).fetchall()
    known, packs = catalog.checks(), catalog.all_packs()
    for row in rows:
        check, pack = known.get(row["check_id"]), packs.get(row["pack"])
        row["title"] = check.title if check else row["check_id"]
        row["unit"] = check.unit if check else ""
        row["pack_title"] = pack.title if pack else row["pack"]
    return run | {"results": rows}


@router.post("/api/runs/{run_id}/cancel", status_code=202)
def cancel_run(run_id: uuid.UUID, request: Request, who: CallerDep, database: DbDep) -> dict[str, Any]:
    with database.connection() as conn:
        run = _run_row(conn, run_id)
        if run["status"] not in ("queued", "running"):
            raise RunConflict("This run has already finished")
        _audit(conn, who, "run.cancelled", {"run_id": str(run_id)}, run["site_id"])
    _engine(request).cancel(run_id)
    return {"id": run_id}


def _event(number: int, name: str, data: dict[str, Any]) -> str:
    return f"id: {number}\nevent: {name}\ndata: {json.dumps(data, default=str)}\n\n"


@router.get("/api/runs/{run_id}/events")
def run_events(run_id: uuid.UUID, request: Request, database: DbDep) -> StreamingResponse:
    engine = _engine(request)
    live = engine.live(run_id)
    with database.connection() as conn:
        run = _run_row(conn, run_id)
    header = request.headers.get("last-event-id", "")
    start = int(header) if header.isascii() and header.isdigit() and len(header) < 10 else 0

    async def follow() -> AsyncIterator[str]:
        if live is None:
            yield _event(1, "finished", {"status": run["status"], "message": run["message"]})
            return
        sent, quiet = start, 0
        while True:
            waiting = live.events[sent:]
            for name, data in waiting:
                sent += 1
                yield _event(sent, name, data)
                if name == "finished":
                    return
            quiet = 0 if waiting else quiet + 1
            if quiet and quiet % 50 == 0:
                yield ": still running\n\n"
            if engine.closing or (live.finished.is_set() and sent >= len(live.events)):
                return
            await asyncio.sleep(0.3)

    return StreamingResponse(follow(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})


# Schedules --------------------------------------------------------------------------
def _schedule(row: dict[str, Any]) -> dict[str, Any]:
    return row | {"at_time": row["at_time"].strftime("%H:%M") if row["at_time"] else None}


def _schedule_values(conn: psycopg.Connection[Any], body: ScheduleIn) -> dict[str, Any]:
    site = sites.load(conn, body.site_id)
    values: dict[str, Any] = {
        "site_id": site.id,
        "kind": body.kind,
        "packs": [],
        "every_minutes": None,
        "days": None,
        "at_time": None,
        "send_report": "never",
        "enabled": body.enabled,
    }
    if body.kind == "collection":
        return values | {"every_minutes": body.every_minutes or 5}
    if not body.days or not body.at_time:
        raise sites.Invalid("Choose at least one day and a time")
    packs = [p.id for p in choose_packs(site, body.packs)]
    return values | {
        "packs": packs,
        "days": sorted(set(body.days)),
        "at_time": datetime.strptime(body.at_time, "%H:%M").time(),  # noqa: DTZ007 - a clock time, no date
        "send_report": body.send_report,
    }


def _one_collection(conn: psycopg.Connection[Any], values: dict[str, Any], own_id: int) -> None:
    conn.execute("SELECT 1 FROM sites WHERE id = %s FOR UPDATE", (values["site_id"],))
    found = conn.execute(
        "SELECT 1 FROM schedules WHERE site_id = %s AND kind = 'collection' AND id <> %s",
        (values["site_id"], own_id),
    ).fetchone()
    if values["kind"] == "collection" and found:
        raise RunConflict("This site already has a trend collection. Change that one instead.")


@router.get("/api/schedules")
def list_schedules(database: DbDep) -> list[dict[str, Any]]:
    with database.connection() as conn:
        rows = conn.execute(
            "SELECT s.*, t.name AS site_name, t.config ->> 'timezone' AS timezone FROM schedules s"
            " JOIN sites t ON t.id = s.site_id ORDER BY lower(t.name), s.kind, s.id"
        ).fetchall()
    return [_schedule(r) for r in rows]


@router.post("/api/schedules", status_code=201)
def add_schedule(body: ScheduleIn, who: CallerDep, database: DbDep) -> dict[str, Any]:
    with database.connection() as conn:
        values = _schedule_values(conn, body)
        _one_collection(conn, values, 0)
        row = conn.execute(
            "INSERT INTO schedules (site_id, kind, packs, every_minutes, days, at_time, send_report, enabled)"
            " VALUES (%(site_id)s, %(kind)s, %(packs)s, %(every_minutes)s, %(days)s, %(at_time)s,"
            " %(send_report)s, %(enabled)s) RETURNING *",
            values,
        ).fetchone()
        assert row is not None
        _audit(conn, who, "schedule.created", {"id": row["id"]} | values, body.site_id)
        return _schedule(row)


@router.put("/api/schedules/{schedule_id}")
def change_schedule(schedule_id: int, body: ScheduleIn, who: CallerDep, database: DbDep) -> dict[str, Any]:
    with database.connection() as conn:
        old = conn.execute("SELECT * FROM schedules WHERE id = %s FOR UPDATE", (schedule_id,)).fetchone()
        if not old:
            raise sites.NotFound("That schedule does not exist")
        if (old["site_id"], old["kind"]) != (body.site_id, body.kind):
            raise sites.Invalid("The site and kind of a schedule cannot be changed. Add a new one instead.")
        values = _schedule_values(conn, body)
        _one_collection(conn, values, schedule_id)
        moved = (old["days"], old["at_time"]) != (values["days"], values["at_time"])
        # Without a last start, a time that has just passed today is not run late.
        row = conn.execute(
            "UPDATE schedules SET packs = %(packs)s, every_minutes = %(every_minutes)s, days = %(days)s,"
            " at_time = %(at_time)s, send_report = %(send_report)s, enabled = %(enabled)s,"
            " paused_reason = NULL, last_started = CASE WHEN %(moved)s THEN NULL ELSE last_started END"
            " WHERE id = %(id)s RETURNING *",
            values | {"id": schedule_id, "moved": moved},
        ).fetchone()
        assert row is not None
        detail = {"id": schedule_id, "changes": _pairs({k: old[k] for k in values}, values)}
        _audit(conn, who, "schedule.changed", detail, body.site_id)
        return _schedule(row)


@router.delete("/api/schedules/{schedule_id}", status_code=204)
def delete_schedule(schedule_id: int, who: CallerDep, database: DbDep) -> None:
    with database.connection() as conn:
        row = conn.execute("DELETE FROM schedules WHERE id = %s RETURNING *", (schedule_id,)).fetchone()
        if not row:
            raise sites.NotFound("That schedule does not exist")
        _audit(conn, who, "schedule.deleted", {"id": schedule_id, "kind": row["kind"]}, row["site_id"])


@router.get("/api/collections")
def list_collections(
    site_id: int, database: DbDep, limit: Annotated[int, Query(ge=1, le=1000)] = 100
) -> list[dict[str, Any]]:
    with database.connection() as conn:
        return conn.execute(
            "SELECT id, source, window_start, window_end, status, rows, error FROM collections"
            " WHERE site_id = %s ORDER BY window_end DESC, id DESC LIMIT %s",
            (site_id, limit),
        ).fetchall()


# Settings -----------------------------------------------------------------------------
def _settings(conn: psycopg.Connection[Any]) -> dict[str, Any]:
    return app_settings.stored(conn) | {"mail_account": sites.mail_state(conn)}


@router.get("/api/settings")
def get_settings(database: DbDep) -> dict[str, Any]:
    with database.connection() as conn:
        return _settings(conn)


@router.put("/api/settings")
def change_settings(
    request: Request, body: dict[str, Any], who: CallerDep, database: DbDep
) -> dict[str, Any]:
    """Takes one or more groups, and in each group only what changes."""
    with database.connection() as conn:
        changes = sites.change_settings(conn, body)
        _audit(conn, who, "settings.changed", changes)
        new = _settings(conn)
        chosen = app_settings.stored(conn)["logs"]
    if "logs" in changes:
        request.app.state.logs.configure(**chosen)
    return new


@router.put("/api/settings/mail-password")
def save_mail_password(body: AccountIn, who: CallerDep, database: DbDep, safe: VaultDep) -> dict[str, Any]:
    name = body.username.strip()
    if not name or not name.isprintable():
        raise sites.Invalid("Enter the user name for the mail server")
    with database.connection() as conn:
        if not app_settings.stored(conn)["mail"]["host"]:
            raise sites.Invalid("Save the mail server first. The password is kept for that server only.")
        sites.save_mail_password(conn, safe, name, Secret(body.secret.get_secret_value()))
        _audit(conn, who, "account.saved", {"kind": "mail"}, None, name)
        return sites.mail_state(conn)


@router.delete("/api/settings/mail-password", status_code=204)
def delete_mail_password(who: CallerDep, database: DbDep) -> None:
    with database.connection() as conn:
        row = conn.execute(
            "DELETE FROM accounts WHERE site_id IS NULL AND kind = 'mail' RETURNING username"
        ).fetchone()
        if not row:
            raise sites.NotFound("No mail password is saved")
        _audit(conn, who, "account.deleted", {"kind": "mail"}, None, row["username"])


@router.post("/api/settings/mail-test")
def test_mail(request: Request, who: CallerDep, database: DbDep, safe: VaultDep) -> dict[str, Any]:
    from app import notify

    settings: Settings = request.app.state.settings
    with database.connection() as conn:
        mail = app_settings.stored(conn)["mail"]
        if not mail["host"] or not mail["from"] or not mail["to"]:
            raise sites.Invalid("Save the mail server, the sender and a recipient first")
    try:
        with database.connection() as conn:
            result = notify.send_test(conn, settings, safe, who)
        outcome = {"sent": bool(result.sent), "reason": result.reason}
    except Exception as err:  # noqa: BLE001 - a failed test is recorded as failed, never left out
        log.error("The mail test failed: %s", fault(err))
        outcome = {"sent": False, "reason": f"Sending failed ({type(err).__name__})"}
    with database.connection() as conn:
        _audit(conn, who, "mail.tested", {"server": mail["host"], "recipients": mail["to"]} | outcome)
    return outcome


# Audit trail ----------------------------------------------------------------------------
AUDIT_COLUMNS = ("id", "at", "event", "client", "operator", "account", "site_id", "detail", "hash")


@router.get("/api/audit")
def list_audit(
    who: CallerDep,
    database: DbDep,
    before: Annotated[int | None, Query(ge=1, le=2**62)] = None,
    event: Annotated[str | None, Query(max_length=60)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[dict[str, Any]]:
    with database.connection() as conn:
        if before is None:
            _audit(conn, who, "audit.viewed", {"event": event})
        return conn.execute(
            "SELECT id, at, event, client, operator, account, site_id, detail, hash FROM audit"
            " WHERE (%(before)s::bigint IS NULL OR id < %(before)s)"
            " AND (%(event)s::text IS NULL OR event = %(event)s) ORDER BY id DESC LIMIT %(limit)s",
            {"before": before, "event": event, "limit": limit},
        ).fetchall()


@router.get("/api/audit/verify")
def verify_audit(request: Request, database: DbDep) -> dict[str, Any]:
    with database.connection() as conn:
        return audit.verify(conn, request.app.state.settings.anchor_dir).as_dict()


def csv_cell(value: Any) -> str:
    """Text from a server or a person must not run as a formula when the file is opened in Excel."""
    if value is None:
        return ""
    text = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)
    return f"'{text}" if text.lstrip()[:1] in ("=", "+", "-", "@") or text[:1] in ("\t", "\r", "\n") else text


def _csv_rows(database: Database, last: int) -> Iterator[str]:
    with database.connection() as conn, conn.cursor(name="audit_csv") as cur:
        cur.itersize = 1000
        cur.execute(
            "SELECT id, at, event, client, operator, account, site_id, detail, hash FROM audit"
            " WHERE id <= %s ORDER BY id",
            (last,),
        )
        yield "\ufeff" + ",".join(AUDIT_COLUMNS) + "\r\n"
        for row in cur:
            line = io.StringIO()
            csv.writer(line).writerow([csv_cell(row[c]) for c in AUDIT_COLUMNS])
            yield line.getvalue()


@router.get("/api/audit.csv")
def audit_csv(who: CallerDep, database: DbDep) -> StreamingResponse:
    with database.connection() as conn:
        last = audit.record(
            conn, "audit.exported", client=who.client, operator=who.operator, detail={"format": "csv"}
        )
    name = f"audit-{datetime.now(UTC):%Y%m%d-%H%M}.csv"
    return StreamingResponse(
        _csv_rows(database, last),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.get("/healthz")
def healthz(database: DbDep) -> JSONResponse:
    with database.connection() as conn:
        conn.execute("SELECT 1")
    return JSONResponse({"status": "ok"})
