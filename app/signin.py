"""Proves a password on one server before it is used anywhere else.

One mistake must be one failed logon, not one per server. Refusals are counted in the database, and an
account that reached the limit is not tried again until the time has passed.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import psycopg
import requests

from app import audit, settings, sites
from app.context import RemotePowerShell
from app.db import Database
from app.logs import note
from app.models import CloudCredential, RemoteError, SignInRefused, Site, WindowsCredential
from app.routes.deps import Caller
from app.vault import Vault

log = logging.getLogger("citrix_health.signin")
Connect = Callable[[Site, WindowsCredential], RemotePowerShell]
Credential = WindowsCredential | CloudCredential
SIGNED_IN = ("denied", "script", "missing_tool")  # these answers come only after the password was accepted
REFUSED = "The user name or password was refused. Nothing else was tried."
REFUSED_BEFORE = "The user name or password was refused. A test or run just before this one found that, so it was not tried again."
# The page tells by the words above that the Windows account is meant (see web/js/identity.js).
CLOUD_REFUSED_BEFORE = "Citrix Cloud refused the API client. A test or run just before this one found that, so it was not tried again."
REMEMBER_SECONDS = 3600  # longer than any request waits for its turn


class SignInBlocked(Exception):
    """Too many refusals. Nothing was tried."""

    def __init__(self, message: str, until: datetime | None = None) -> None:
        super().__init__(message)
        self.until = until


class SignInUnproven(Exception):
    """No server could confirm the password, so the run stops. It does not count as a refusal."""


class SignInRepeated(SignInRefused):
    """The same password was refused while this request waited for its turn. It was not sent again."""


def account_name(credential: Credential) -> str:
    return credential.username if isinstance(credential, WindowsCredential) else credential.client_id


def normalise(name: str) -> str:
    """CORP\\jdoe and jdoe@corp.example count as one account."""
    name = name.strip().casefold()
    if "\\" in name:
        return name.rsplit("\\", 1)[1]
    return name.split("@", 1)[0]


def blocked_until(conn: psycopg.Connection[Any], name: str) -> datetime | None:
    limit = settings.stored(conn)["logon_limit"]
    row = conn.execute(
        "SELECT count(*) AS n, (array_agg(at ORDER BY at DESC))[%(tries)s] + %(minutes)s * interval '1 minute'"
        " AS until FROM logon_refusals"
        " WHERE account = %(account)s AND at > now() - %(minutes)s * interval '1 minute'",
        {"tries": limit["tries"], "minutes": limit["minutes"], "account": normalise(name)},
    ).fetchone()
    return row["until"] if row and row["n"] >= limit["tries"] else None


class SignIn:
    def __init__(self, db: Database, vault: Vault, connect: Connect) -> None:
        self._db = db
        self._vault = vault
        self._connect = connect
        self._locks: dict[str, threading.Lock] = {}
        self._lock = threading.Lock()
        self._key = secrets.token_bytes(32)
        self._refusals: dict[bytes, float] = {}  # keyed hash of a name and password -> when it was refused

    def _account_lock(self, name: str) -> threading.Lock:
        with self._lock:
            return self._locks.setdefault(normalise(name), threading.Lock())

    @contextmanager
    def _alone(self, name: str, check: Callable[[], None]) -> Iterator[None]:
        """One sign-in per account at a time. `check` can end the wait, for example when the run is cancelled."""
        lock = self._account_lock(name)
        check()
        while not lock.acquire(timeout=0.5):
            check()
        try:
            check()
            yield
        finally:
            lock.release()

    def check_limit(self, credential: Credential, caller: Caller, site_id: int | None) -> None:
        name = account_name(credential)
        with self._db.connection() as conn:
            until = blocked_until(conn, name)
            if until:
                detail = {"reason": "Too many refusals", "until": until.isoformat()}
                _record(conn, "account.refused", caller, name, site_id, detail)
        if until:
            who = "account" if isinstance(credential, WindowsCredential) else "API client"
            what = f"Sign-in not tried: this {who} was refused too often"
            note(log, logging.WARNING, what, account=name, until=until.isoformat())
            raise SignInBlocked(
                f"This {who} was refused too often. To avoid locking it out, it is not tried again until"
                f" {until:%Y-%m-%d %H:%M} UTC.",
                until,
            )

    def _hash(self, credential: Credential) -> bytes:
        """Only this process can make it, and it is never stored or logged."""
        secret = (
            credential.password if isinstance(credential, WindowsCredential) else credential.client_secret
        )
        text = f"{account_name(credential).casefold()}\0{secret.reveal()}"
        return hmac.digest(self._key, text.encode("utf-8", "surrogatepass"), hashlib.sha256)

    def _check_repeated(
        self, credential: Credential, caller: Caller, site_id: int | None, since: float
    ) -> None:
        """Requests can overlap. The same password must not be refused once for each of them."""
        with self._lock:
            refused_at = self._refusals.get(self._hash(credential))
        if refused_at is None or refused_at < since:
            return
        name = account_name(credential)
        with self._db.connection() as conn:
            _record(
                conn,
                "account.refused",
                caller,
                name,
                site_id,
                {"reason": "The same password was just refused"},
            )
        note(log, logging.WARNING, "Sign-in not tried: the same password was just refused", account=name)
        windows = isinstance(credential, WindowsCredential)
        raise SignInRepeated(REFUSED_BEFORE if windows else CLOUD_REFUSED_BEFORE)

    def _refused(self, credential: Credential, caller: Caller, site_id: int | None, target: str) -> None:
        name = account_name(credential)
        now = time.monotonic()
        with self._lock:
            self._refusals = {k: at for k, at in self._refusals.items() if now - at < REMEMBER_SECONDS}
            self._refusals[self._hash(credential)] = now
        with self._db.connection() as conn:
            conn.execute("INSERT INTO logon_refusals (account) VALUES (%s)", (normalise(name),))
            paused = sites.mark_refused(conn, self._vault, credential)
            detail = {"target": target, "paused_sites": paused}
            _record(conn, "logon.failed", caller, name, site_id, detail)
        what = f"{target} refused the user name or password"
        note(log, logging.WARNING, what, server=target, account=name, paused_sites=paused or None)

    def windows(
        self,
        site: Site,
        credential: WindowsCredential,
        caller: Caller,
        check: Callable[[], None] = lambda: None,
        tried: dict[str, RemoteError | None] | None = None,
    ) -> GuardedPowerShell:
        """Sign in once. The result runs scripts and stops everything if the account is refused later.

        `check` is called before each server and raises when the work must stop. `tried` is filled with what
        each asked server said; None means that it accepted the account without any complaint."""
        said = {} if tried is None else tried

        def on_refused(target: str) -> None:
            self._refused(credential, caller, site.id, target)

        guard = GuardedPowerShell(self._connect(site, credential), on_refused)
        since = time.monotonic()
        with self._alone(credential.username, check):
            self._check_repeated(credential, caller, site.id, since)
            self.check_limit(credential, caller, site.id)
            targets = sites.sign_in_targets(site)

            def accepted(how: str, target: str) -> bool:
                check()
                try:
                    found = self._try(guard, credential, how, target, said)
                except SignInUnproven:
                    check()  # stopped meanwhile: that is the reason to give, not the server
                    raise
                if not found:
                    check()
                return found

            if targets and not any(accepted(how, target) for how, target in targets):
                raise SignInUnproven(
                    "None of the site's servers could be reached, so the password could not be checked."
                    " Check the server names, the network or VPN, and that remote management is on."
                )
        return guard

    @staticmethod
    def _try(
        guard: GuardedPowerShell,
        credential: WindowsCredential,
        how: str,
        target: str,
        said: dict[str, RemoteError | None],
    ) -> bool:
        """True when this target accepted the password; False when it could not be reached."""

        def ask() -> None:
            if how == "winrm":
                guard.inner.run(target, "whoami", {}, 30)
            else:
                from app.connect.smb import SmbShare

                SmbShare(credential).check(target)

        def proof() -> None:
            try:
                ask()
            except RemoteError as err:
                said[target] = err
                raise
            said[target] = None

        try:
            guard.prove(target, proof)
        except RemoteError as err:
            what = f"The account could not be checked on {target}: {err}"
            note(log, logging.WARNING, what, server=target, method=how, error=err.kind)
            if _never_connected(err):
                return False
            raise SignInUnproven(f"The password could not be checked on {target}: {err}") from err
        note(log, logging.INFO, f"{target} accepted the account", method=how, account=credential.username)
        return True

    def cloud(
        self,
        site: Site,
        credential: CloudCredential,
        caller: Caller,
        check: Callable[[], None] = lambda: None,
    ) -> None:
        from app.connect.cloud import CloudClient

        since = time.monotonic()
        with self._alone(credential.client_id, check):
            self._check_repeated(credential, caller, site.id, since)
            self.check_limit(credential, caller, site.id)
            try:
                CloudClient(site, credential, check_cancelled=check).sign_in()
            except RemoteError as err:
                if err.kind != "auth":
                    check()
                    raise SignInUnproven(f"Citrix Cloud sign-in did not work: {err}") from err
                self._refused(credential, caller, site.id, "Citrix Cloud")
                raise SignInRefused("Citrix Cloud refused the API client. Nothing else was tried.") from err
        note(log, logging.INFO, "Citrix Cloud accepted the API client", account=credential.client_id)


def _never_connected(err: RemoteError) -> bool:
    """A timeout after connecting may hide a refusal, so only a failed connection allows the next server."""
    timed_out = err.kind == "timeout" and isinstance(err.__cause__, requests.exceptions.ConnectTimeout)
    return err.kind == "unreachable" or timed_out


def _record(
    conn: psycopg.Connection[Any],
    event: str,
    caller: Caller,
    account: str,
    site_id: int | None,
    detail: dict[str, Any],
) -> None:
    audit.record(
        conn,
        event,
        client=caller.client,
        operator=caller.operator,
        account=account,
        site_id=site_id,
        detail=detail,
    )


class GuardedPowerShell:
    """Runs scripts, but never lets many servers refuse the same wrong password.

    Until one server has accepted the account, scripts run one at a time. If a server refuses it later, the
    server that accepted it is asked once more: if that one now refuses too, everything stops.
    """

    def __init__(self, inner: RemotePowerShell, on_refused: Callable[[str], None]) -> None:
        self.inner = inner
        self._on_refused = on_refused
        self._proof: Callable[[], None] | None = None
        self._stopped = False
        self._lock = threading.RLock()

    @property
    def refused(self) -> bool:
        return self._stopped

    def prove(self, target: str, proof: Callable[[], None]) -> None:
        try:
            proof()
        except RemoteError as err:
            if err.kind == "auth":
                self._stop(target, err)
            if err.kind not in SIGNED_IN:
                raise
        self._proof = proof

    def _stop(self, target: str, err: RemoteError) -> None:
        self._stopped = True
        self._on_refused(target)
        raise SignInRefused(REFUSED) from err

    def _check(self) -> None:
        if self._stopped:
            raise SignInRefused(REFUSED)

    def run(
        self, host: str, script: str, params: dict[str, Any] | None = None, timeout: int = 60
    ) -> list[dict[str, Any]]:
        self._check()
        if self._proof is None:
            with self._lock:
                self._check()
                if self._proof is None:
                    return self._first(host, script, params, timeout)
        try:
            return self.inner.run(host, script, params, timeout)
        except RemoteError as err:
            if err.kind == "auth":
                self._ask_again(host)
            raise

    def also(self, target: str, action: Callable[[], None]) -> None:
        """Something else that signs in with the same account, such as opening a share, under the same rule."""
        self._check()
        try:
            action()
        except RemoteError as err:
            if err.kind == "auth":
                self._ask_again(target)
            raise

    def _first(
        self, host: str, script: str, params: dict[str, Any] | None, timeout: int
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        failure: list[RemoteError] = []

        def attempt() -> None:
            try:
                rows.extend(self.inner.run(host, script, params, timeout))
            except RemoteError as err:
                failure.append(err)
                raise

        self.prove(host, attempt)
        self._proof = lambda: self.inner.run(host, "whoami", {}, 30) and None
        if failure:
            raise failure[0]
        return rows

    def _ask_again(self, host: str) -> None:
        what = f"{host} refused an account that was accepted before. The first server is asked once more"
        note(log, logging.WARNING, what, server=host)
        with self._lock:
            self._check()
            try:
                if self._proof:
                    self._proof()
            except RemoteError as err:
                if err.kind == "auth":
                    self._stop(host, err)


class NoWindowsAccount:
    """Stands in for remote PowerShell when a run has no Windows account."""

    def run(
        self, host: str, script: str, params: dict[str, Any] | None = None, timeout: int = 60
    ) -> list[dict[str, Any]]:
        raise RemoteError("auth", "No Windows account was given for this run")
