"""The web app: start-up, request checks, security headers and error answers."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psycopg
from anyio import to_thread
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from psycopg_pool import PoolClosed, PoolTimeout
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import audit, logs, sites
from app import settings as app_settings
from app.cleanup import Cleaner
from app.db import Database, log_changes
from app.logs import fault
from app.models import SignInRefused
from app.routes import cleanup, core, profiles, reports, trends
from app.routes import logs as log_routes
from app.routes.deps import caller
from app.runs import RunConflict, RunEngine
from app.schedule import Scheduler
from app.settings import Settings
from app.signin import Connect, SignInBlocked, SignInUnproven
from app.vault import Vault

log = logging.getLogger("citrix_health")
web_log = logging.getLogger("citrix_health.web")
WEB = Path(__file__).resolve().parent.parent / "web"
READING = ("GET", "HEAD")
MAX_BODY = 2 * 1024 * 1024
PLAIN_NAME = re.compile(r"[a-z_]{1,30}")
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self';"
        " connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), geolocation=(), microphone=(), payment=(), usb=()",
}


class Guard:
    """Refuses requests that another website or host name caused, and adds the security headers."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app
        self._noted: dict[tuple[str, str], float] = {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._app(scope, receive, send)
            return
        if scope["type"] != "http":
            return  # no WebSocket is offered
        request = Request(scope)
        status, start = 0, time.perf_counter()

        async def send_safe(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                _add_headers(MutableHeaders(scope=message), request.url.path)
            await send(message)

        refusal = refuse(request.method, request.url.path, request.headers, self._hosts(request))
        if refusal:
            await JSONResponse({"message": refusal[1]}, refusal[0])(scope, receive, send_safe)
            await to_thread.run_sync(self._note, request, "request.refused", refusal[1], refusal[0], True)
            _log_request(request, refusal[0], start, refusal[1])
            return
        try:
            await self._app(scope, receive, send_safe)
        except Exception as err:  # noqa: BLE001 - the message could hold entered data, so only its place is logged
            method, path = request.method[:10], request.url.path[:200]
            route = getattr(scope.get("route"), "path", path)
            text = f"{method} {route} failed: {type(err).__name__}"
            logs.note(web_log, logging.ERROR, text, method=method, path=path, fault=fault(err))
            if status:
                raise ConnectionAbortedError("The answer was cut off by a fault") from None
            answer = JSONResponse(
                {"message": "Something went wrong in the app. The Logs page shows where."}, 500
            )
            await answer(scope, receive, send_safe)
        finally:
            _log_request(request, status, start, getattr(request.state, "reason", None))
        if request.method not in READING and status >= 400:
            await to_thread.run_sync(self._note, request, "request.failed", "Not done", status, False)

    @staticmethod
    def _hosts(request: Request) -> list[str]:
        return request.app.state.settings.allowed_hosts

    def _note(self, request: Request, event: str, reason: str, status: int, sparingly: bool) -> None:
        """The request is already refused, so a failure to write this entry is only logged."""
        who = caller(request)
        now = time.monotonic()
        if sparingly:
            self._noted = {k: at for k, at in self._noted.items() if now - at < 60}
            if (who.client, reason) in self._noted:
                return
            self._noted[(who.client, reason)] = now
        detail = {
            "method": request.method[:10],
            "path": request.url.path[:200],
            "status": status,
            "reason": reason,
        }
        try:
            with request.app.state.db.connection() as conn:
                audit.record(conn, event, client=who.client, operator=who.operator, detail=detail)
        except Exception as err:  # noqa: BLE001
            if hasattr(request.state, "no_database"):
                return  # the entry of the request says so already
            log.error("A refused request could not be written to the audit trail: %s", fault(err))


def _query_names(query: str) -> list[str]:
    """Only what looks like a setting of an address. Anything else could be a text somebody pasted there."""
    pairs = [part.partition("=") for part in query.split("&") if part]
    return sorted({name if has and PLAIN_NAME.fullmatch(name) else "other" for name, has, _ in pairs})[:20]


def _log_request(request: Request, status: int, start: float, reason: str | None = None) -> None:
    """Never the body, nor the values after the question mark: only their names."""
    method, path = request.method[:10], request.url.path[:200]
    reading_logs = method == "GET" and path.startswith("/api/logs")  # or the page would fill what it shows
    if path in ("/healthz", "/favicon.ico") or path.startswith("/static/") or reading_logs:
        return
    level = logging.WARNING if status >= 500 else logging.INFO if status >= 400 else logging.DEBUG
    logs.note(
        web_log,
        level,
        f"{method} {path}: {reason or status or 'cut off'}",
        logs.since(start),
        method=method,
        path=path,
        query=_query_names(request.url.query) or None,
        status=status,
        fault=getattr(request.state, "no_database", None),
        client=request.client.host if request.client else None,
    )


def _add_headers(headers: MutableHeaders, path: str) -> None:
    for name, value in SECURITY_HEADERS.items():
        headers.setdefault(name, value)  # a report page brings its own, equally strict, policy
    headers.setdefault("Cache-Control", "no-store" if path.startswith("/api/") else "no-cache")


def refuse(method: str, path: str, headers: Headers, allowed: list[str]) -> tuple[int, str] | None:
    """(status, reason) when a request must not be served."""
    host = headers.get("host", "")
    try:
        name = urlsplit(f"//{host}").hostname or ""
    except ValueError:
        name = ""
    if name.casefold() not in allowed or len(headers.getlist("host")) != 1:
        return 403, "This address is not allowed. Open the page at http://127.0.0.1 with the app's port."
    origin = headers.get("origin")
    if origin is not None and urlsplit(origin).netloc.casefold() != host.casefold():
        return 403, "Requests from another website are refused"
    site = headers.get("sec-fetch-site", "same-origin")
    if path.startswith("/api/") and site not in ("same-origin", "none"):
        return 403, "Requests from another website are refused"
    if method in READING:
        return None
    if headers.get("x-requested-with") != "citrix-health":
        return 403, "The request did not come from this app's page"
    if "transfer-encoding" in headers:
        return 411, "The request does not state its size"
    size = headers.get("content-length", "0")
    if not size.isascii() or not size.isdigit() or int(size[:12]) > MAX_BODY:
        return 413, "The request is too large"
    return None


# Error answers ---------------------------------------------------------------
STATUS: dict[type[Exception], int] = {
    sites.Invalid: 400,
    sites.NotFound: 404,
    sites.AccountUnavailable: 409,
    RunConflict: 409,
    SignInRefused: 422,
    SignInUnproven: 502,
    SignInBlocked: 429,
    logs.Unavailable: 503,
}
HTTP_TEXT = {404: "Not found", 405: "That is not possible here"}


def _known(status: int) -> Callable[[Request, Exception], Response]:
    def answer(request: Request, err: Exception) -> Response:
        if isinstance(err, sites.Invalid):
            request.state.reason = err.logged  # for the log, which otherwise has only the number
        elif isinstance(err, logs.Unavailable):
            request.state.reason = str(err)
        return JSONResponse({"message": str(err)}, status)

    return answer


def _http_error(_request: Request, err: Exception) -> Response:
    assert isinstance(err, HTTPException)
    text = HTTP_TEXT.get(err.status_code, str(err.detail))
    return JSONResponse({"message": text}, err.status_code, headers=err.headers)


def _not_valid(request: Request, err: Exception) -> Response:
    """Names the field, never the value: the value may be a password typed in the wrong place."""
    assert isinstance(err, RequestValidationError)
    fields: list[str] = []
    for one in err.errors():
        if one["type"] == "extra_forbidden":
            continue
        names = [str(p) for p in one["loc"][1:] if isinstance(p, str) and p.isidentifier() and p.islower()]
        if one["type"] != "json_invalid" and names and names[-1] not in fields:
            fields.append(names[-1])
    text = "The request is not valid" + (f". Check: {', '.join(fields[:5])}" if fields else "")
    request.state.reason = text
    return JSONResponse({"message": text}, 422)


def _no_database(request: Request, err: Exception) -> Response:
    request.state.reason = "The database is not available"
    request.state.no_database = fault(err)
    return JSONResponse({"message": "The database is not available. Try again in a minute."}, 503)


def create_app(
    settings: Settings | None = None, start_scheduler: bool = True, connect: Connect | None = None
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            await to_thread.run_sync(_open, app, settings, start_scheduler, connect)
            yield
        finally:
            await to_thread.run_sync(_close, app)

    app = FastAPI(title="Citrix health", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    for kind, status in STATUS.items():
        app.add_exception_handler(kind, _known(status))
    app.add_exception_handler(HTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _not_valid)
    for gone in (psycopg.OperationalError, psycopg.InterfaceError, PoolTimeout, PoolClosed):
        app.add_exception_handler(gone, _no_database)
    app.add_middleware(Guard)
    for part in (core, profiles, cleanup, trends, reports, log_routes):
        app.include_router(part.router)
    app.add_api_route("/", _index, methods=["GET"], include_in_schema=False)
    app.mount("/static", StaticFiles(directory=WEB, check_dir=False))
    return app


def _index() -> Response:
    page = WEB / "index.html"
    if not page.is_file():
        raise HTTPException(404)
    return FileResponse(page)


def _open(app: FastAPI, given: Settings | None, start_scheduler: bool, connect: Connect | None) -> None:
    _log_to_container()
    folder = given.log_dir if given else app_settings.log_folder()
    state: Any = app.state
    state.logs = logs.LogStore(folder)
    state.logs.start()
    logs.note(
        log, logging.INFO, f"The app starts, version {app_settings.VERSION}", version=app_settings.VERSION
    )
    try:
        _open_parts(state, given, start_scheduler, connect)
    except Exception as err:
        log.error("The app could not start: %s", fault(err))
        raise


def _log_to_container() -> None:
    """As short as ever: the details are for the Logs page only."""
    logging.getLogger("uvicorn.access").addFilter(logs.without_query)
    root = logging.getLogger()
    if root.handlers:
        return
    handler = logging.StreamHandler()
    handler.setLevel(logging.INFO)
    handler.setFormatter(logs.MaskedFormatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root.addHandler(handler)
    root.setLevel(logging.INFO)


def _open_parts(state: Any, given: Settings | None, start_scheduler: bool, connect: Connect | None) -> None:
    if given is None:
        added = app_settings.trust_authorities()
        logs.note(log, logging.DEBUG, f"Own certificate authority files: {added}", files=added)
    settings = given or app_settings.load_settings()
    state.settings = settings
    state.db = Database(settings.database_url)
    state.vault = Vault(settings.vault_key)
    more = {"connect": connect} if connect else {}
    state.engine = RunEngine(state.db, settings, state.vault, **more)
    state.cleaner = Cleaner(state.db, state.vault, state.engine.sign_in)
    state.scheduler = Scheduler(state.db, settings, state.vault, state.engine, state.cleaner.recover)
    with state.db.connection() as conn:
        log_changes(conn)  # before the next line, which it compares with
        audit.record(conn, "app.started", client="app", detail={"version": app_settings.VERSION})
        state.logs.configure(**app_settings.stored(conn)["logs"])
    lost = state.engine.recover() + state.cleaner.recover(restart=True)
    logs.note(log, logging.INFO, "The app is ready", scheduler=start_scheduler, runs_cut_off=lost)
    if start_scheduler:
        state.scheduler.start()


def _close(app: FastAPI) -> None:
    state: Any = app.state
    try:
        for part in ("scheduler", "cleaner", "engine", "db"):
            if hasattr(state, part):
                getattr(state, part).close()
        logs.note(log, logging.INFO, "The app stopped")
    finally:
        if hasattr(state, "logs"):
            state.logs.close()


app = create_app()
