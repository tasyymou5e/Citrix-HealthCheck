"""Types shared by every part of the app. Collectors report values; judges decide what they mean."""

from __future__ import annotations

import socket
import ssl
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from app.context import Context

Status = Literal["ok", "info", "warning", "error", "unknown", "not_applicable"]
Kind = Literal["onprem", "cloud", "demo"]
Read = Literal["ok", "failed", "not_applicable"]
RecordKind = Literal["session_latency", "logon", "host_sample", "probe", "failure", "profile"]


@dataclass(frozen=True)
class Verdict:
    status: Status
    text: str = ""


@dataclass(frozen=True)
class Observation:
    check: str
    entity: str
    read: Read
    value: Any = None  # must be JSON-serialisable
    reason: str | None = None


Judge = Callable[[Any, dict[str, Any]], Verdict]  # (value, thresholds) -> Verdict


@dataclass(frozen=True)
class Check:
    id: str  # as in the check list, e.g. "DDC-05"
    title: str
    kinds: frozenset[str]  # subset of {"onprem", "cloud"}
    judge: Judge
    unit: str = ""
    value_doc: str = ""  # exact shape of value, so another collector can produce the same
    thresholds: dict[str, Any] = field(default_factory=dict)  # defaults this judge reads; editable per site
    needs_pvs: bool = False


@dataclass(frozen=True)
class Pack:
    id: str
    title: str
    description: str  # one plain sentence for the person choosing packs
    checks: tuple[str, ...]
    collect: Callable[[Context], None]
    needs_windows: bool = True
    # Used instead of `collect` on a Citrix Cloud site. None means `collect` serves both kinds.
    collect_cloud: Callable[[Context], None] | None = None
    # On a cloud site the pack can run without a Windows account (its server checks become not_applicable).
    needs_pvs: bool = False


class Secret:
    """A string that does not show itself in logs, errors or reprs."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "***"

    __str__ = __repr__

    def __reduce__(self):  # noqa: ANN204
        raise TypeError("A secret cannot be pickled")


@dataclass(frozen=True)
class WindowsCredential:
    username: str  # DOMAIN\user or user@domain
    password: Secret


@dataclass(frozen=True)
class CloudCredential:
    client_id: str
    client_secret: Secret


@dataclass(frozen=True)
class Site:
    """Where to run. Every field is set in the web page. `config` holds the lists below."""

    id: int | None  # None: typed in the page and not saved
    name: str
    kind: Kind
    config: dict[str, Any]
    thresholds: dict[str, Any]

    def get(self, key: str) -> Any:
        value = self.config.get(key)
        return CONFIG_DEFAULTS[key] if value is None else value


# Every site setting, with its default. Keys marked T are targets: changing one invalidates saved accounts.
CONFIG_DEFAULTS: dict[str, Any] = {
    "controllers": [],  # T host names, on-premises
    "storefront_servers": [],  # T
    "license_server": "",  # T blank: use the name the site reports only if it is also entered here
    "cloud_connectors": [],  # T
    "pvs_servers": [],  # T
    "profile_shares": [],  # T [{"path": "\\\\srv\\share", "engine": "auto|FSLogix|CPM"}]
    "domain_controller": "",  # T blank: profiles of people who left cannot be looked for
    "monitor_url": "",  # T Director OData address; blank: https then http on each controller in turn
    "cloud_customer_id": "",  # T
    "cloud_region": "us",  # T us | eu | ap-s | jp
    "cloud_site_id": "",  # T blank: first site returned
    "tcp_targets": [],  # T [{"host": "gw", "port": 443}]
    "ping_targets": [],  # T host names
    "probe_sources": [],  # T Windows PCs that run the probes over WinRM; empty: the container does it
    "sampled_hosts": [],  # T session hosts sampled for trends
    "winrm_transport": "http",  # T http (5985, message encryption) | https (5986)
    "winrm_auth": "negotiate",  # T negotiate | kerberos | ntlm
    "verify_tls": True,  # T
    "watched_processes": ["Hyperspace", "HyperspaceWeb", "EpicWebBlob"],
    "known_domains": [],
    "exclusions": [],  # name patterns with * and ?, applied to results
    "timezone": "UTC",
    "shift_windows": ["06:30-07:30", "18:30-19:30"],
    "max_machines": 5000,
}
TARGET_KEYS: tuple[str, ...] = (
    "controllers",
    "storefront_servers",
    "license_server",
    "cloud_connectors",
    "pvs_servers",
    "profile_shares",
    "domain_controller",
    "monitor_url",
    "cloud_customer_id",
    "cloud_region",
    "cloud_site_id",
    "tcp_targets",
    "ping_targets",
    "probe_sources",
    "sampled_hosts",
    "winrm_transport",
    "winrm_auth",
    "verify_tls",
)


class Cancelled(Exception):
    """The person cancelled the run."""


class SignInRefused(Exception):
    """The account was refused before anything was collected. The run stops."""


class RemoteError(Exception):
    """A read failed. `kind` is stable; the message is safe to show and never holds a secret."""

    def __init__(
        self,
        kind: Literal["auth", "unreachable", "timeout", "denied", "missing_tool", "script", "protocol"],
        message: str,
    ) -> None:
        super().__init__(message)
        self.kind = kind


def network_fault(err: BaseException) -> Literal["name", "refused", "timeout", "tls"] | None:
    """Why a connection failed. The libraries wrap the system's error, so the whole chain is looked at."""
    seen: set[int] = set()
    now: BaseException | None = err
    while now is not None and id(now) not in seen:
        seen.add(id(now))
        if isinstance(now, socket.gaierror):
            return "name"
        if isinstance(now, ConnectionRefusedError):
            return "refused"
        if isinstance(now, ssl.SSLError):
            return "tls"
        if isinstance(now, TimeoutError):
            return "timeout"
        now = now.__cause__ or now.__context__
    return None
