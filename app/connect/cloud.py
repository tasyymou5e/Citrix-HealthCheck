"""Reads Citrix Cloud (Citrix DaaS) with an API client. The only POST is the sign-in; all else is GET."""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable, Iterator
from http.cookiejar import DefaultCookiePolicy
from typing import Any
from urllib.parse import quote, urlsplit

import requests

from app.logs import timed
from app.models import CloudCredential, RemoteError, Site

# The secret is only ever sent to one of these. The region is looked up here and never becomes part of a name.
HOSTS = {
    "us": "https://api.cloud.com",
    "eu": "https://api.cloud.com",
    "ap-s": "https://api.cloud.com",
    "jp": "https://api.citrixcloud.jp",
}
MANAGE = "/cvad/manage/"
MONITOR = "/monitorodata/"
ME = f"{MANAGE}me"
SAFE = "/?$=&,()':;*@%"
RETRY = {429, 502, 503, 504}
TRIES = 5
log = logging.getLogger("citrix_health.cloud")
LONGEST_WAIT = 60.0
MAX_PAGES = 20_000
TIMEOUT = (10, 90)
EARLY = 300.0  # a token is replaced this many seconds before it ends
REFUSED = "Citrix Cloud refused the client ID or secret"


class CloudClient:
    """Safe to use from several threads. A refused API client is remembered and not sent again."""

    def __init__(
        self,
        site: Site,
        credential: CloudCredential,
        *,
        sleep: Callable[[float], object] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        check_cancelled: Callable[[], None] = lambda: None,
    ) -> None:
        self._host = HOSTS.get(str(site.get("cloud_region") or "us"), "")
        if not self._host:
            raise RemoteError(
                "protocol", "The Citrix Cloud region is not known. Choose one in the site settings"
            )
        self._customer = str(site.get("cloud_customer_id") or "").strip()
        if not self._customer or not self._customer.isascii() or not self._customer.isprintable():
            raise RemoteError("protocol", "Enter the Citrix Cloud customer ID in the site settings")
        self._site_id = str(site.get("cloud_site_id") or "").strip()
        self._credential = credential
        self._sleep = sleep
        self._clock = clock
        self._check_cancelled = check_cancelled
        self._token = ""
        self._token_ends = 0.0
        self._refused = False
        self._token_lock = threading.Lock()
        self._site_lock = threading.Lock()
        self._session = requests.Session()
        self._session.trust_env = False  # no proxy, and no other account from a netrc file
        self._session.verify = os.environ.get("REQUESTS_CA_BUNDLE") or True
        self._session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))

    # Public ----------------------------------------------------------------
    def sign_in(self) -> None:
        """Gets a token. RemoteError "auth" means Citrix refused the client; any other kind proves nothing."""
        self._valid_token()

    def site_id(self) -> str:
        """The site ID from the settings, or the first site of the customer."""
        with self._site_lock:
            if not self._site_id:
                self._site_id = _first_site(self._page(self._host + ME), self._customer)
            return self._site_id

    def get(self, path: str) -> Iterator[dict[str, Any]]:
        """Every row of a list, page by page, or the one object at `path`. Raises RemoteError.

        `path` starts with /cvad/manage/ or /monitorodata/.
        """
        url = self._host + quote(path, safe=SAFE)
        if path.startswith(MONITOR):
            return self._pages(url, "value", _monitor_link)
        if path.startswith(MANAGE):
            return self._pages(url, "Items", _continued)
        raise RemoteError("protocol", "The app asked Citrix Cloud for an address it does not use")

    # Pages -----------------------------------------------------------------
    def _pages(
        self, first: str, name: str, following: Callable[[str, dict[str, Any]], str | None]
    ) -> Iterator[dict[str, Any]]:
        url, seen = first, {first}
        for _ in range(MAX_PAGES):
            page = self._page(url)
            if name not in page:
                if url != first or name == "value":
                    raise RemoteError("protocol", "The Citrix Cloud answer was not the expected data")
                yield page
                return
            rows = page[name]
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise RemoteError("protocol", "The Citrix Cloud answer was not the expected data")
            yield from rows
            link = following(first, page)
            if link is None:
                return
            if link in seen:
                raise RemoteError("protocol", "Citrix Cloud sent the same page twice")
            seen.add(link)
            url = link
        raise RemoteError("protocol", "Citrix Cloud sent too many pages")

    def _page(self, url: str) -> dict[str, Any]:
        token = self._valid_token()
        response = self._send(
            "GET", url, lambda: self._session.get(url, headers=self._headers(url, token), **_OPTIONS)
        )
        if response.status_code == 401:  # the token ended early, so try once with a new one
            token = self._valid_token(rejected=token)
            response = self._send(
                "GET", url, lambda: self._session.get(url, headers=self._headers(url, token), **_OPTIONS)
            )
        return _object(response)

    def _headers(self, url: str, token: str) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Authorization": f"CwsAuth Bearer={token}",
            "Citrix-CustomerId": self._customer,
        }
        path = url.removeprefix(self._host)
        if path.startswith(MANAGE) and path != ME and not path.startswith(f"{MANAGE}Sites"):
            headers["Citrix-InstanceId"] = self.site_id()
        return headers

    # Sign-in ---------------------------------------------------------------
    def _valid_token(self, rejected: str = "") -> str:
        """The current token, or a new one when it is about to end or is the one that was rejected."""
        with self._token_lock:
            if self._refused:
                raise RemoteError("auth", REFUSED)
            if not self._token or self._token == rejected or self._clock() >= self._token_ends:
                self._renew()
            return self._token

    def _renew(self) -> None:
        self._token = ""
        url = f"{self._host}/cctrustoauth2/{quote(self._customer, safe='')}/tokens/clients"
        form = {
            "grant_type": "client_credentials",
            "client_id": self._credential.client_id,
            "client_secret": self._credential.client_secret.reveal(),
        }
        started = self._clock()
        headers = {"Accept": "application/json"}
        response = self._send(
            "POST", url, lambda: self._session.post(url, data=form, headers=headers, **_OPTIONS)
        )
        status = response.status_code
        if status == 401:
            self._refused = True
            raise RemoteError("auth", REFUSED)
        if status != 200:
            raise RemoteError("protocol", f"Citrix Cloud sign-in answered with HTTP {status}{_hint(status)}")
        try:
            answer = response.json()
            token, seconds = answer["access_token"], float(answer.get("expires_in") or 3600)
        except (ValueError, TypeError, KeyError, AttributeError):
            token, seconds = None, 0.0
        if not isinstance(token, str) or not token or not token.isascii() or not token.isprintable():
            raise RemoteError("protocol", "Citrix Cloud sign-in gave no token")
        self._token = token
        self._token_ends = started + max(seconds - EARLY, seconds / 2)

    # Requests --------------------------------------------------------------
    def _send(self, method: str, url: str, call: Callable[[], requests.Response]) -> requests.Response:
        """The log gets the address only: the headers and the form hold the token and the secret."""
        parts = urlsplit(url)
        with timed(log, f"{method} {parts.path} from {parts.hostname}", server=parts.hostname) as found:
            return self._after_tries(call, found)

    def _after_tries(self, call: Callable[[], requests.Response], found: dict[str, Any]) -> requests.Response:
        for attempt in range(1, TRIES + 1):
            self._check_cancelled()
            found["tries"] = attempt
            response = _attempt(call)
            found["status"] = response.status_code
            if response.status_code not in RETRY:
                return response
            if attempt < TRIES:
                self._wait(_delay(response, attempt))
        status = response.status_code
        raise RemoteError(
            "timeout", f"Citrix Cloud stayed too busy to answer (HTTP {status}). Try again later"
        )

    def _wait(self, seconds: float) -> None:
        while seconds > 0:
            self._check_cancelled()
            self._sleep(min(1.0, seconds))
            seconds -= 1.0


_OPTIONS: dict[str, Any] = {"timeout": TIMEOUT, "allow_redirects": False}


def _attempt(call: Callable[[], requests.Response]) -> requests.Response:
    # `from None`: the library's errors can hold the request, and with it the token or the secret.
    try:
        return call()
    except requests.exceptions.SSLError:
        raise RemoteError("unreachable", "The Citrix Cloud TLS certificate is not trusted") from None
    except requests.exceptions.Timeout:
        raise RemoteError("timeout", "Citrix Cloud did not answer in time") from None
    except requests.exceptions.RequestException:
        raise RemoteError("unreachable", "Citrix Cloud did not accept a connection") from None


def _delay(response: requests.Response, attempt: int) -> float:
    try:
        asked = float(response.headers.get("Retry-After", ""))
    except ValueError:
        asked = 0.0
    if not 0 <= asked < float("inf"):
        asked = 0.0
    return min(max(asked, 2.0**attempt), LONGEST_WAIT)


def _hint(status: int) -> str:
    return ". Check the customer ID and the region" if status in (400, 403, 404) else ""


def _object(response: requests.Response) -> dict[str, Any]:
    status = response.status_code
    if status == 401:
        raise RemoteError("auth", "Citrix Cloud did not accept its own sign-in token (HTTP 401)")
    if status == 403:
        raise RemoteError(
            "denied", "The API client signed in but may not read this in Citrix Cloud (HTTP 403)"
        )
    if status != 200:
        raise RemoteError("protocol", f"Citrix Cloud answered with HTTP {status}")
    try:
        page = response.json()
    except ValueError:
        page = None
    if not isinstance(page, dict):
        raise RemoteError("protocol", "The Citrix Cloud answer was not the expected data")
    return page


def _continued(first: str, page: dict[str, Any]) -> str | None:
    token = page.get("ContinuationToken")
    if not token:
        return None
    return f"{first}{'&' if '?' in first else '?'}continuationToken={quote(str(token), safe='')}"


def _monitor_link(first: str, page: dict[str, Any]) -> str | None:
    """The next page of the same list on our own host, whatever server name the link has."""
    link = page.get("@odata.nextLink")
    if not link:
        return None
    start, there = first.partition("?")[0], urlsplit(str(link))
    if there.path.rstrip("/").rpartition("/")[2].casefold() != start.rpartition("/")[2].casefold():
        raise RemoteError("protocol", "Citrix Cloud sent a next page of another list")
    return f"{start}?{quote(there.query, safe=SAFE + '+')}"


def _first_site(me: dict[str, Any], customer: str) -> str:
    customers = [c for c in me.get("Customers") or [] if isinstance(c, dict)]
    ours = [c for c in customers if str(c.get("Id")).casefold() == customer.casefold()]
    for one in ours or (customers if len(customers) == 1 else []):
        for site in one.get("Sites") or []:
            if site.get("Id"):
                return str(site["Id"])
    raise RemoteError("protocol", "Citrix Cloud lists no Citrix DaaS site for this customer and API client")
