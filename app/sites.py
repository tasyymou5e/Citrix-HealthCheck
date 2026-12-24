"""Sites, their settings, and the accounts saved for them."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import re
from collections.abc import Callable
from typing import Any, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import psycopg
from psycopg.types.json import Jsonb

from app import catalog, settings
from app.connect.odata import service_address
from app.connect.winrm import valid_host
from app.db import clean
from app.models import CONFIG_DEFAULTS, TARGET_KEYS, CloudCredential, Secret, Site, WindowsCredential
from app.vault import Vault, VaultError

AccountKind = Literal["windows", "cloud", "mail"]
MAX_ITEMS = 500
SHARE = re.compile(r'^\\\\([^\\/:*?"<>|\s]+)\\([^\\/:*?"<>|]+)((?:\\[^\\/:*?"<>|]+)*)\\?$')
SHIFT = re.compile(r"^([01]\d|2[0-3]):[0-5]\d-([01]\d|2[0-3]):[0-5]\d$")
WINDOWS_NAME = re.compile(r'^([^\\/@\[\]:;|=,+*?<>"\s]+\\[^\\/\[\]:;|=,+*?<>"]+|[^\\@\s]+@[^\\@\s]+)$')


class Invalid(Exception):
    """A setting is not acceptable. The message is safe to show. `logged` replaces one that repeats the value."""

    def __init__(self, message: str, logged: str | None = None) -> None:
        super().__init__(message)
        self.logged = logged or message


class NotFound(Exception):
    pass


class AccountUnavailable(Exception):
    """A saved account cannot be used until the person acts."""


# Settings checks ------------------------------------------------------------
def _text(name: str, value: Any, limit: int = 200) -> str:
    if not isinstance(value, str) or len(value) > limit or any(not c.isprintable() for c in value):
        raise Invalid(f"{name}: enter plain text of at most {limit} characters")
    return value.strip()


def _host(name: str, value: Any) -> str:
    host = _text(name, value, 253)
    if not valid_host(host):
        raise Invalid(f"{name}: a server name is not valid. Use a name or an IP address only.")
    return host


def _list(name: str, value: Any, each: Callable[[str, Any], Any]) -> list[Any]:
    if not isinstance(value, list) or len(value) > MAX_ITEMS:
        raise Invalid(f"{name}: enter a list of at most {MAX_ITEMS} items")
    found: list[Any] = []
    for item in value:
        one = each(name, item)
        if one not in found and one != "":
            found.append(one)
    return found


def _number(name: str, value: Any, lowest: int, highest: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not lowest <= value <= highest:
        raise Invalid(f"{name}: enter a whole number from {lowest} to {highest}")
    return value


def _choice(*allowed: str) -> Callable[[str, Any], str]:
    def check(name: str, value: Any) -> str:
        if value not in allowed:
            raise Invalid(f"{name}: choose one of {', '.join(allowed)}")
        return str(value)

    return check


def _share(name: str, value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or not set(value) <= {"path", "engine"}:
        raise Invalid(f"{name}: each share needs a path and an engine")
    path = _text(name, value.get("path"), 400).rstrip("\\")
    match = SHARE.match(path)
    if (
        not match
        or not valid_host(match[1])
        or any(p.strip() in (".", "..", "") for p in path[2:].split("\\"))
    ):
        raise Invalid(f"{name}: enter a path such as \\\\server\\share, without . or .. parts")
    return {"path": path, "engine": _choice("auto", "FSLogix", "CPM")(name, value.get("engine", "auto"))}


def _tcp_target(name: str, value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {"host", "port"}:
        raise Invalid(f"{name}: each target needs a host and a port")
    return {"host": _host(name, value["host"]), "port": _number(name, value["port"], 1, 65535)}


def _url(name: str, value: Any) -> str:
    url = _text(name, value, 500)
    if not url:
        return ""
    try:
        parts = urlsplit(url)
        host, _port = parts.hostname, parts.port
    except ValueError:
        raise Invalid(f"{name}: that is not a web address") from None
    if parts.scheme not in ("http", "https") or not host or not valid_host(host):
        raise Invalid(f"{name}: enter an address that starts with https:// or http://")
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise Invalid(f"{name}: enter the address without a user name, password or ? part")
    return url


def _monitor_url(name: str, value: Any) -> str:
    url = _url(name, value)
    try:
        return service_address(url) if url else ""
    except ValueError as err:
        raise Invalid(f"{name}: {err}") from None


def _timezone(name: str, value: Any) -> str:
    zone = _text(name, value, 64)
    try:
        ZoneInfo(zone)
    except (ValueError, OSError, LookupError):
        raise Invalid(f"{name}: that time zone is not known. Use a name such as America/New_York.") from None
    return zone


def _shift(name: str, value: Any) -> str:
    if not isinstance(value, str) or not SHIFT.match(value):
        raise Invalid(f"{name}: enter times such as 06:30-07:30")
    return value


def _yes_no(name: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise Invalid(f"{name}: choose yes or no")
    return value


def _word(name: str, value: Any) -> str:
    word = _text(name, value, 64)
    if word and not re.fullmatch(r"[A-Za-z0-9_.-]+", word):
        raise Invalid(f"{name}: use letters, numbers, dots and dashes only")
    return word


def _optional_host(name: str, value: Any) -> str:
    return "" if value == "" else _host(name, value)


def _each(check: Callable[[str, Any], Any]) -> Callable[[str, Any], Any]:
    return lambda name, value: _list(name, value, check)


CONFIG_CHECKS: dict[str, Callable[[str, Any], Any]] = {
    "controllers": _each(_host),
    "storefront_servers": _each(_host),
    "license_server": _optional_host,
    "cloud_connectors": _each(_host),
    "pvs_servers": _each(_host),
    "profile_shares": _each(_share),
    "domain_controller": _optional_host,
    "monitor_url": _monitor_url,
    "cloud_customer_id": _word,
    "cloud_region": _choice("us", "eu", "ap-s", "jp"),
    "cloud_site_id": _word,
    "tcp_targets": _each(_tcp_target),
    "ping_targets": _each(_host),
    "probe_sources": _each(_host),
    "sampled_hosts": _each(_host),
    "winrm_transport": _choice("http", "https"),
    "winrm_auth": _choice("negotiate", "kerberos", "ntlm"),
    "verify_tls": _yes_no,
    "watched_processes": _each(_text),
    "known_domains": _each(_text),
    "exclusions": _each(_text),
    "timezone": _timezone,
    "shift_windows": _each(_shift),
    "max_machines": lambda name, value: _number(name, value, 1, 100_000),
}


def check_config(config: dict[str, Any]) -> dict[str, Any]:
    """Every setting, checked. Missing ones get their default."""
    if set(config) - set(CONFIG_DEFAULTS):
        raise Invalid("The site has a setting this version does not know")
    return {
        key: CONFIG_CHECKS[key](key, default if config.get(key) is None else config[key])
        for key, default in CONFIG_DEFAULTS.items()
    }


def _same_type(value: Any, default: Any) -> bool:
    if isinstance(default, bool) or isinstance(value, bool):
        return isinstance(default, bool) and isinstance(value, bool)
    if isinstance(default, (int, float)):
        return isinstance(value, (int, float)) and math.isfinite(value)
    if isinstance(default, list):
        return isinstance(value, list) and len(value) <= MAX_ITEMS and all(isinstance(v, str) for v in value)
    return isinstance(value, str) and len(value) <= 500


def check_thresholds(given: dict[str, Any]) -> dict[str, Any]:
    known = {name: value for check in catalog.checks().values() for name, value in check.thresholds.items()}
    kept: dict[str, Any] = {}
    for name, value in given.items():
        if name not in known:
            raise Invalid("The site has a limit that no check uses")
        if value is None or value == known[name]:
            continue
        if not _same_type(value, known[name]):
            raise Invalid(
                f"{name}: the limit must be the same kind of value as its default ({known[name]!r})"
            )
        kept[name] = clean(value)
    return kept


# Sites ----------------------------------------------------------------------
def to_site(row: dict[str, Any]) -> Site:
    return Site(row["id"], row["name"], row["kind"], row["config"], row["thresholds"])


def load(conn: psycopg.Connection[Any], site_id: int) -> Site:
    row = conn.execute("SELECT * FROM sites WHERE id = %s", (site_id,)).fetchone()
    if not row:
        raise NotFound("That site does not exist")
    return to_site(row)


def as_dict(site: Site) -> dict[str, Any]:
    config = {key: site.get(key) for key in CONFIG_DEFAULTS}
    return {
        "id": site.id,
        "name": site.name,
        "kind": site.kind,
        "config": config,
        "thresholds": site.thresholds,
    }


def fingerprint(site: Site) -> str:
    """Changes when any target or connection setting changes, whatever the order or case of the names."""

    def plain(value: Any) -> Any:
        if isinstance(value, list):
            return sorted((plain(v) for v in value), key=lambda v: json.dumps(v, sort_keys=True))
        if isinstance(value, dict):
            return {k: plain(v) for k, v in value.items()}
        return value.casefold() if isinstance(value, str) else value

    # Order matters only for the first controller: Monitor requests go there, and to the next when it is away.
    targets = {key: plain(site.get(key)) for key in TARGET_KEYS}
    if not targets["domain_controller"]:
        # It came later than the first saved accounts. Left out while empty, so they stay good.
        del targets["domain_controller"]
    targets["first_controller"] = plain((site.get("controllers") or [""])[0])
    return _digest(["site", site.id, site.kind, targets])


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def sign_in_targets(site: Site) -> list[tuple[Literal["winrm", "smb"], str]]:
    """Where the Windows account can be tried, in order, each once."""
    hosts: list[str] = []
    for key in ("controllers", "cloud_connectors", "storefront_servers", "pvs_servers"):
        hosts += site.get(key)
    hosts += [site.get("license_server")] if site.get("license_server") else []
    hosts += site.get("sampled_hosts") + site.get("probe_sources")
    found: dict[str, tuple[Literal["winrm", "smb"], str]] = {}
    for host in hosts:
        found.setdefault(host.casefold(), ("winrm", host))
    for share in site.get("profile_shares"):
        found.setdefault(share["path"].casefold(), ("smb", share["path"]))
    return list(found.values())


# Accounts -------------------------------------------------------------------
def check_windows_name(name: str) -> str:
    name = name.strip()
    if len(name) > 256 or not name.isprintable() or not WINDOWS_NAME.match(name):
        raise Invalid("Enter the user name as DOMAIN\\user or user@domain")
    return name


def _mail_fingerprint(mail: dict[str, Any]) -> str:
    return _digest(["mail", str(mail["host"]).casefold(), mail["port"], mail["tls"]])


def save_account(
    conn: psycopg.Connection[Any], vault: Vault, site: Site, kind: AccountKind, username: str, secret: Secret
) -> None:
    """Saved for the site's present targets. Schedules that waited for this password start again."""
    _store(conn, vault, site.id, kind, username, secret, fingerprint(site))
    conn.execute("UPDATE schedules SET paused_reason = NULL WHERE site_id = %s", (site.id,))


def _store(
    conn: psycopg.Connection[Any],
    vault: Vault,
    site_id: int | None,
    kind: AccountKind,
    username: str,
    secret: Secret,
    mark: str,
) -> None:
    conn.execute(
        "INSERT INTO accounts (site_id, kind, username, secret, fingerprint) VALUES (%s, %s, %s, %s, %s)"
        " ON CONFLICT (site_id, kind) DO UPDATE SET username = EXCLUDED.username, secret = EXCLUDED.secret,"
        " fingerprint = EXCLUDED.fingerprint, status = 'ready', updated_at = now()",
        (site_id, kind, username, vault.encrypt(secret, site_id, kind, username, mark), mark),
    )


def accounts(conn: psycopg.Connection[Any], site: Site) -> list[dict[str, Any]]:
    mark = fingerprint(site)
    rows = conn.execute(
        "SELECT kind, username, fingerprint, status, updated_at FROM accounts WHERE site_id = %s ORDER BY kind",
        (site.id,),
    ).fetchall()
    return [
        {
            "kind": r["kind"],
            "username": r["username"],
            "state": _state(r, mark),
            "updated_at": r["updated_at"],
        }
        for r in rows
    ]


def _state(row: dict[str, Any], mark: str) -> str:
    if row["fingerprint"] != mark:
        return "needs_password"
    return "refused" if row["status"] == "refused" else "ready"


def load_account(
    conn: psycopg.Connection[Any], vault: Vault, site: Site, kind: Literal["windows", "cloud"]
) -> WindowsCredential | CloudCredential:
    label = "Windows account" if kind == "windows" else "Citrix Cloud API client"
    row = conn.execute("SELECT * FROM accounts WHERE site_id = %s AND kind = %s", (site.id, kind)).fetchone()
    if not row:
        raise AccountUnavailable(f"No {label} is saved for this site")
    state = _state(row, fingerprint(site))
    if state == "needs_password":
        raise AccountUnavailable(
            f"The site's servers changed after the {label} was saved. Enter its password again."
        )
    if state == "refused":
        raise AccountUnavailable(f"The saved {label} was refused. Enter its password again.")
    try:
        secret = vault.decrypt(row["secret"], site.id, kind, row["username"], row["fingerprint"])
    except VaultError as err:
        raise AccountUnavailable(str(err)) from None
    if kind == "windows":
        return WindowsCredential(row["username"], secret)
    return CloudCredential(row["username"], secret)


def mark_refused(
    conn: psycopg.Connection[Any], vault: Vault, credential: WindowsCredential | CloudCredential
) -> list[int]:
    """Mark every saved copy of this same name and password, and pause the schedules that use them."""
    kind = "windows" if isinstance(credential, WindowsCredential) else "cloud"
    name, secret = _parts(credential)
    paused: list[int] = []
    for row in conn.execute("SELECT * FROM accounts WHERE kind = %s", (kind,)).fetchall():
        if row["username"].casefold() != name.casefold():
            continue
        try:
            same = vault.decrypt(row["secret"], row["site_id"], kind, row["username"], row["fingerprint"])
        except VaultError:
            continue
        if same.reveal() != secret.reveal():
            continue
        conn.execute("UPDATE accounts SET status = 'refused' WHERE id = %s", (row["id"],))
        pause(conn, row["site_id"], "The saved account was refused. Enter its password again to continue.")
        paused.append(row["site_id"])
    return paused


def mark_mail_refused(conn: psycopg.Connection[Any], vault: Vault, name: str, password: Secret) -> None:
    """Stop using the saved mail password, unless another one was saved in the meantime."""
    row = conn.execute("SELECT * FROM accounts WHERE site_id IS NULL AND kind = 'mail'").fetchone()
    if not row or row["username"] != name:
        return
    try:
        same = vault.decrypt(row["secret"], None, "mail", row["username"], row["fingerprint"])
    except VaultError:
        return
    if same.reveal() == password.reveal():
        conn.execute("UPDATE accounts SET status = 'refused' WHERE id = %s", (row["id"],))


def _parts(credential: WindowsCredential | CloudCredential) -> tuple[str, Secret]:
    if isinstance(credential, WindowsCredential):
        return credential.username, credential.password
    return credential.client_id, credential.client_secret


def pause(conn: psycopg.Connection[Any], site_id: int, reason: str) -> None:
    conn.execute(
        "UPDATE schedules SET paused_reason = %s WHERE site_id = %s AND enabled AND paused_reason IS NULL",
        (reason, site_id),
    )


# Mail account and app settings ----------------------------------------------
def save_mail_password(conn: psycopg.Connection[Any], vault: Vault, username: str, secret: Secret) -> None:
    _store(conn, vault, None, "mail", username, secret, _mail_fingerprint(settings.stored(conn)["mail"]))


def mail_state(conn: psycopg.Connection[Any]) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM accounts WHERE site_id IS NULL AND kind = 'mail'").fetchone()
    if not row:
        return {"state": "none", "username": None}
    mark = _mail_fingerprint(settings.stored(conn)["mail"])
    return {"state": _state(row, mark), "username": row["username"]}


def mail_account(conn: psycopg.Connection[Any], vault: Vault) -> tuple[str, Secret]:
    """User name and password for the mail server. Raises AccountUnavailable with a reason to show."""
    row = conn.execute("SELECT * FROM accounts WHERE site_id IS NULL AND kind = 'mail'").fetchone()
    if not row:
        raise AccountUnavailable("No mail password is saved")
    if row["fingerprint"] != _mail_fingerprint(settings.stored(conn)["mail"]):
        raise AccountUnavailable("The mail server changed. Enter the mail password again.")
    if row["status"] == "refused":
        raise AccountUnavailable("The mail server refused the saved password. Enter the mail password again.")
    try:
        return row["username"], vault.decrypt(
            row["secret"], None, "mail", row["username"], row["fingerprint"]
        )
    except VaultError as err:
        raise AccountUnavailable(str(err)) from None


def _address(name: str, value: Any) -> str:
    address = _text(name, value, 254)
    if address and not re.fullmatch(r"[^@\s<>,;\"]+@[^@\s<>,;\"]+", address):
        raise Invalid(
            f"{name}: {address} is not a plain e-mail address", f"{name}: one is not a plain e-mail address"
        )
    return address


def _logo(name: str, value: Any) -> str:
    if not isinstance(value, str) or len(value) > 700_000:
        raise Invalid(f"{name}: use a PNG picture of at most 500 KB")
    try:
        picture = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise Invalid(f"{name}: that is not a PNG picture") from None
    if picture and not picture.startswith(b"\x89PNG\r\n\x1a\n"):
        raise Invalid(f"{name}: that is not a PNG picture")
    return value


def _range(lowest: int, highest: int) -> Callable[[str, Any], int]:
    return lambda name, value: _number(name, value, lowest, highest)


SETTING_CHECKS: dict[str, dict[str, Callable[[str, Any], Any]]] = {
    "mail": {
        "enabled": _yes_no,
        "host": _optional_host,
        "port": _range(1, 65535),
        "tls": _choice("starttls", "tls", "none"),
        "from": _address,
        "to": _each(_address),
        "use_password": _yes_no,
        "format": _choice("html", "docx", "both"),
    },
    "syslog": {
        "enabled": _yes_no,
        "host": _optional_host,
        "port": _range(1, 65535),
        "protocol": _choice("udp", "tcp"),
    },
    "retention": {
        "raw_days": _range(1, 365),
        "hourly_months": _range(1, 60),
        "run_months": _range(1, 120),
    },
    "logon_limit": {"tries": _range(1, 10), "minutes": _range(5, 1440)},
    "report": {"logo_png_base64": _logo, "mask_users": _yes_no},
    "logs": {"verbose": _yes_no, "keep_days": _range(1, 365), "max_mb": _range(10, 5000)},
}


# The names on the Settings page, so that a message points at the right box.
SETTING_NAMES: dict[tuple[str, str], str] = {
    ("mail", "enabled"): "Send reports by mail",
    ("mail", "host"): "Mail server",
    ("mail", "port"): "Mail server port",
    ("mail", "tls"): "Mail security",
    ("mail", "from"): "Sender",
    ("mail", "to"): "Recipients",
    ("mail", "use_password"): "The mail server needs a sign-in",
    ("mail", "format"): "Send as",
    ("syslog", "enabled"): "Send results to a syslog server",
    ("syslog", "host"): "Syslog server",
    ("syslog", "port"): "Syslog server port",
    ("syslog", "protocol"): "Syslog protocol",
    ("retention", "raw_days"): "Single readings, in days",
    ("retention", "hourly_months"): "Hourly figures, in months",
    ("retention", "run_months"): "Runs and their results, in months",
    ("logon_limit", "tries"): "Refused sign-ins before the app stops",
    ("logon_limit", "minutes"): "Within how many minutes",
    ("report", "logo_png_base64"): "Logo",
    ("report", "mask_users"): "Hide user names in reports",
    ("logs", "verbose"): "Verbose log",
    ("logs", "keep_days"): "Days to keep log entries",
    ("logs", "max_mb"): "Largest size of the log, in MB",
}


def change_settings(conn: psycopg.Connection[Any], given: dict[str, Any]) -> dict[str, Any]:
    """Save the groups that were sent. Returns old and new values of what changed, for the audit trail."""
    now = settings.stored(conn)
    changes: dict[str, Any] = {}
    for group, values in given.items():
        checks = SETTING_CHECKS.get(group)
        if checks is None or not isinstance(values, dict) or set(values) - set(checks):
            raise Invalid("The request has a setting this version does not know")
        new = now[group] | {
            name: checks[name](SETTING_NAMES[group, name], value) for name, value in values.items()
        }
        if group in ("mail", "syslog") and new["enabled"] and not new["host"]:
            raise Invalid(f"{SETTING_NAMES[group, 'host']}: enter the server before turning this on")
        if group == "mail" and new["enabled"] and not (new["from"] and new["to"]):
            raise Invalid(
                "Sender and Recipients: enter the sender and at least one recipient before turning this on"
            )
        if group == "mail" and new["use_password"] and new["tls"] == "none":
            raise Invalid("Mail security: a password can be sent only over TLS. Choose STARTTLS or TLS.")
        changed = {
            name: {"old": _brief(name, now[group][name]), "new": _brief(name, new[name])}
            for name in new
            if new[name] != now[group][name]
        }
        if changed:
            changes[group] = {("sign_in" if n == "use_password" else n): v for n, v in changed.items()}
            conn.execute(
                "INSERT INTO app_settings (key, value) VALUES (%s, %s)"
                " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                (group, Jsonb(new)),
            )
    return changes


def _brief(name: str, value: Any) -> Any:
    return f"picture, {len(value)} characters" if name == "logo_png_base64" and value else value
