"""Reads the on-premises Citrix Monitor OData service with the entered Windows account."""

from __future__ import annotations

import logging
import os
import posixpath
import time
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import requests
from pypsrp.exceptions import AuthenticationError
from pypsrp.negotiate import HTTPNegotiateAuth

from app.connect.one_proof import guard
from app.logs import note, timed
from app.models import RemoteError, Site, WindowsCredential

log = logging.getLogger("citrix_health.monitor")
SERVICE = "/Citrix/Monitor/OData/v4/Data"
SAFE = "/?$=&,()':;*@%"
RETRY = {429, 502, 503, 504}
TRIES = 5
LONGEST_WAIT = 60.0
MAX_PAGES = 20_000
TIMEOUT = (10, 90)


class ODataClient:
    """Use from one thread at a time. A refused account is remembered and not sent again."""

    def __init__(
        self,
        site: Site,
        credential: WindowsCredential,
        *,
        sleep: Callable[[float], object] = time.sleep,
        check_cancelled: Callable[[], None] = lambda: None,
    ) -> None:
        self._bases = _addresses(site)
        self._sleep = sleep
        self._check_cancelled = check_cancelled
        self._refused = False
        self._session = requests.Session()
        self._session.trust_env = False  # no proxy, and no other account from a netrc file
        self._session.verify = (
            (os.environ.get("REQUESTS_CA_BUNDLE") or True) if site.get("verify_tls") else False
        )
        self._session.auth = HTTPNegotiateAuth(
            username=credential.username,
            password=credential.password.reveal(),
            auth_provider=site.get("winrm_auth"),
            service="HTTP",
        )
        guard(self._session.auth, credential)

    def get(self, path: str) -> Iterator[dict[str, Any]]:
        """Every row of a query such as `Sessions?$filter=...`, page by page. Raises RemoteError."""
        base, page = self._first_page(quote(path, safe=SAFE))
        seen = {f"{base}/{quote(path, safe=SAFE)}"}
        for _ in range(MAX_PAGES):
            yield from page["value"]
            link = page.get("@odata.nextLink")
            if not link:
                return
            url = _next_address(base, link)
            if url in seen:
                raise RemoteError("protocol", "Citrix Monitor sent the same page twice")
            seen.add(url)
            page = self._page(url)
        raise RemoteError("protocol", "Citrix Monitor sent too many pages")

    def _first_page(self, path: str) -> tuple[str, dict[str, Any]]:
        if not self._bases:
            raise RemoteError(
                "protocol", "Enter a Delivery Controller or the Director OData address for this site"
            )
        while True:
            base = self._bases[0]
            try:
                page = self._page(f"{base}/{path}")
            except RemoteError as err:
                if len(self._bases) == 1 or not _not_offered(err):
                    raise
                self._bases.pop(0)
                note(
                    log,
                    logging.INFO,
                    f"No Citrix Monitor service at {_host(base)}. Trying {_host(self._bases[0])}",
                    reason=str(err),
                )
                continue
            del self._bases[1:]
            return base, page

    def _page(self, url: str) -> dict[str, Any]:
        # The path without the options: a filter can hold user names.
        path, options = urlsplit(url).path, urlsplit(url).query.split("&")
        names = [unquote(option.partition("=")[0]) for option in options if option]
        what = f"GET {path} from {_host(url)}"
        with timed(log, what, server=_host(url), path=path, options=names or None) as found:
            page = self._page_after_tries(url, found)
            found["rows"] = len(page["value"])
        return page

    def _page_after_tries(self, url: str, found: dict[str, Any]) -> dict[str, Any]:
        for attempt in range(1, TRIES + 1):
            self._check_cancelled()
            found["tries"] = attempt
            response = self._request(url)
            found["status"] = response.status_code
            if response.status_code not in RETRY:
                return _rows(response)
            if attempt < TRIES:
                delay = _delay(response, attempt)
                found["waited_seconds"] = found.get("waited_seconds", 0) + delay
                self._wait(delay)
        raise RemoteError("timeout", "Citrix Monitor stayed too busy to answer. Try again later.")

    def _wait(self, seconds: float) -> None:
        while seconds > 0:
            self._check_cancelled()
            self._sleep(min(1.0, seconds))
            seconds -= 1.0

    def _request(self, url: str) -> requests.Response:
        if self._refused:
            raise RemoteError("auth", "Citrix Monitor refused the user name or password")
        try:
            response = self._session.get(
                url, timeout=TIMEOUT, allow_redirects=False, headers={"Accept": "application/json"}
            )
        except RemoteError:
            self._refused = True  # the domain refused the account before Citrix Monitor was asked
            raise
        except AuthenticationError as err:
            if "following authentication methods" in str(err):
                self._refused = True
                raise RemoteError("auth", "Citrix Monitor refused the user name or password") from err
            raise RemoteError("protocol", "Citrix Monitor does not offer Windows sign-in") from err
        except requests.exceptions.SSLError as err:
            raise RemoteError("unreachable", "The Citrix Monitor TLS certificate is not trusted") from err
        except requests.exceptions.Timeout as err:
            raise RemoteError("timeout", "Citrix Monitor did not answer in time") from err
        except requests.exceptions.RequestException as err:
            raise RemoteError("unreachable", "Citrix Monitor did not accept a connection") from err
        except Exception as err:  # noqa: BLE001 - sign-in libraries raise many types; their text may hold details
            self._refused = True  # the account may have been sent, so it is not sent again
            raise RemoteError("auth", f"Sign-in to Citrix Monitor failed ({type(err).__name__})") from err
        if response.status_code == 401:
            self._refused = True
            raise RemoteError("auth", "Citrix Monitor refused the user name or password")
        return response


def _host(url: str) -> str:
    """The server and port, without any name or password that stands before them."""
    return urlsplit(url).netloc.rpartition("@")[2]


def service_address(url: str) -> str:
    """The full address of the Monitor service, from the server's address or any first part of the full one.

    Raises ValueError when the path belongs to something else, such as the Director web page."""
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    if path.casefold().startswith("/director"):
        raise ValueError("that is the Director web page. Enter the Delivery Controller's address")
    whole, given = f"{SERVICE}/".casefold(), f"{path}/".casefold()
    if whole.startswith(given) or given.startswith(whole):
        path = SERVICE
    return f"{parts.scheme}://{parts.netloc}{path}"


def _addresses(site: Site) -> list[str]:
    if site.get("monitor_url"):
        return [service_address(site.get("monitor_url"))]
    if not site.get("controllers"):
        return []
    hosts = [f"[{host}]" if ":" in host else host for host in site.get("controllers")]
    return [f"{scheme}://{host}{SERVICE}" for host in hosts for scheme in ("https", "http")]


def _not_offered(err: RemoteError) -> bool:
    """True when this address has no Monitor service, so the next may be tried.

    A refused sign-in or an untrusted certificate never counts, nor does a server that
    connected and then stayed silent: it may have received the password."""
    cause = err.__cause__
    if isinstance(cause, requests.exceptions.SSLError):
        return False
    no_answer = isinstance(cause, requests.exceptions.ConnectionError)
    return no_answer or "HTTP 404" in str(err)


def _next_address(base: str, link: Any) -> str:
    """The next page on our own server, whatever server name the link has."""
    home, there = urlsplit(base), urlsplit(str(link))
    path = there.path if there.path.startswith("/") else f"{home.path}/{there.path}"
    plain = unquote(path)
    if posixpath.normpath(plain) != plain or not plain.casefold().startswith(home.path.casefold() + "/"):
        raise RemoteError("protocol", "Citrix Monitor sent a next page outside its own address")
    query = f"?{there.query}" if there.query else ""
    return f"{home.scheme}://{home.netloc}{quote(path, safe=SAFE)}{quote(query, safe=SAFE)}"


def _delay(response: requests.Response, attempt: int) -> float:
    try:
        asked = float(response.headers.get("Retry-After", ""))
    except ValueError:
        asked = 0.0
    return min(max(asked, 2.0**attempt), LONGEST_WAIT)


def _rows(response: requests.Response) -> dict[str, Any]:
    status = response.status_code
    if status == 403:
        raise RemoteError("denied", "The account signed in but may not read Citrix Monitor data")
    if status != 200:
        raise RemoteError("protocol", f"Citrix Monitor answered with HTTP {status}")
    try:
        page = response.json()
    except ValueError as err:
        raise RemoteError("protocol", "The Citrix Monitor answer was not the expected data") from err
    if not isinstance(page, dict) or not isinstance(page.get("value"), list):
        raise RemoteError("protocol", "The Citrix Monitor answer was not the expected data")
    return page
