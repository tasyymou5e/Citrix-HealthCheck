"""The app's own log: what it did, kept in a file on this computer and shown on the Logs page.

It is a SQLite file of its own, not a table in PostgreSQL: it must stay readable when the database is down.
Entries go to a bounded queue and one thread writes them, so logging never slows or fails the app.
Passwords, secrets and tokens are never logged on purpose. A last filter masks what looks like one.
"""

from __future__ import annotations

import contextvars
import json
import logging
import math
import queue
import re
import sqlite3
import threading
import time
import traceback
import unicodedata
from collections.abc import Callable, Iterator
from concurrent.futures import Future, wait
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

from app.models import RemoteError

ROOT = "citrix_health"
FILE = "logs.sqlite3"
LEVELS = ("debug", "info", "warning", "error")  # in the order of their severity, which is what is stored
AREAS = (
    "app web database runs checks winrm smb monitor cloud probe signin schedule notify reports audit library"
).split()
OTHER_NAMES = {"db": "database"}
QUEUE = 20_000
BATCH = 500
LONGEST_MESSAGE = 4000
LONGEST_VALUE = 2000
CARE_SECONDS = 60.0  # between two looks at the age and the size
RETRY_SECONDS = 30.0  # before a log that could not be opened is tried again
CHECKED_WHOLE = 300 * 1024 * 1024  # a larger file is not read through at start, which would take too long
DAY_MS = 24 * 60 * 60 * 1000
MOST_REPEATS = 1000  # different texts that are remembered at a time
REPEAT_SECONDS = 60.0  # in which the same words of a library are written once, and later counted
SMALL_PART = 50  # entries deleted at once when the disk is full
FULL_DISK_SECONDS = 20.0  # for one look at a full disk, as entries wait meanwhile
LARGEST = 2**63 - 1
DAMAGED = "damaged-"
NOT_STORED = "Log entries cannot be stored"
NOT_READ = "Log entries cannot be read"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL, level INTEGER NOT NULL, area TEXT NOT NULL,
  site_id INTEGER, site_name TEXT, run_id TEXT, message TEXT NOT NULL, duration_ms REAL, detail TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS entries_at ON entries (at);
CREATE INDEX IF NOT EXISTS entries_level ON entries (level);
CREATE INDEX IF NOT EXISTS entries_run ON entries (run_id) WHERE run_id IS NOT NULL;
"""
_INSERT = (
    "INSERT INTO entries (at, level, area, site_id, site_name, run_id, message, duration_ms, detail)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


class Unavailable(Exception):
    """The log file cannot be used now."""


# What an entry is about ------------------------------------------------------
class About(NamedTuple):
    site_id: int | None = None
    site_name: str | None = None
    run_id: str | None = None


_NOTHING = About()
_about: contextvars.ContextVar[About] = contextvars.ContextVar("log_about", default=_NOTHING)


@contextmanager
def about(site: Any = None, run_id: object = None) -> Iterator[None]:
    """Every entry made inside, also by a connector, carries this site and run."""
    now = _about.get()
    if site is not None:
        now = now._replace(site_id=site.id, site_name=site.name)
    if run_id is not None:
        now = now._replace(run_id=str(run_id))
    before = _about.set(now)
    try:
        yield
    finally:
        _about.reset(before)


def carry[**P, R](work: Callable[P, R]) -> Callable[P, R]:
    """`work` for another thread, which would otherwise not know the site and run. Use once for each call."""
    context = contextvars.copy_context()

    def run(*args: P.args, **kwargs: P.kwargs) -> R:
        return context.run(work, *args, **kwargs)

    return run


# Making entries ---------------------------------------------------------------
def note(log: logging.Logger, level: int, message: str, ms: float | None = None, **detail: Any) -> None:
    """One entry with named details. A detail that is None is left out."""
    if log.isEnabledFor(level):
        found = {name: value for name, value in detail.items() if value is not None}
        log.log(level, "%s", message, extra={"log_detail": found, "log_ms": ms})


def since(start: float) -> float:
    """Milliseconds since a time.perf_counter() value."""
    return round((time.perf_counter() - start) * 1000, 1)


@contextmanager
def timed(
    log: logging.Logger, what: str, level: int = logging.DEBUG, **detail: Any
) -> Iterator[dict[str, Any]]:
    """One entry when the work ends: how long it took and, if it failed, why. Details can be added on the way."""
    start = time.perf_counter()
    try:
        yield detail
    except RemoteError as err:
        note(log, logging.WARNING, f"{what}: {err}", since(start), **detail | {"error": err.kind})
        raise
    except GeneratorExit:
        raise
    except BaseException as err:
        note(log, level, f"{what}: stopped", since(start), **detail | {"error": fault(err)})
        raise
    status = detail.get("status")
    if isinstance(status, int) and status >= 400:
        note(log, logging.WARNING, f"{what}: HTTP {status}", since(start), **detail)
    else:
        note(log, level, what, since(start), **detail)


class Place(str):
    """Where an error happened. A message in the log gets only its kind, and the details get the place."""

    __slots__ = ("kind",)
    kind: str


def fault(err: BaseException) -> Place:
    """Where an unexpected error happened. Its message is left out: it could hold entered data."""
    frames = traceback.extract_tb(err.__traceback__)[-6:]
    kind = type(err).__name__
    found = Place(f"{kind} at " + " > ".join(f"{f.name}:{f.lineno}" for f in frames) if frames else kind)
    found.kind = kind
    return found


# The last filter ----------------------------------------------------------------
HIDDEN = "[hidden]"
_SECRET_NAME = re.compile(r"passw|pwd|secret|token|authorization|credential|api_?key", re.IGNORECASE)
_SCHEMES = r"CwsAuth\s+Bearer|Bearer|Basic|Negotiate|NTLM|Kerberos|CwsAuth|AUTH\s+PLAIN|AUTH\s+LOGIN"
_SCHEME = re.compile(rf"\b({_SCHEMES})(\s*=\s*|\s+)[\w+/=.~\-]{{8,}}", re.IGNORECASE)
_PAIR = re.compile(
    r"""((?:passw(?:or)?d|passphrase|pwd|secret|token|authorization|api[_-]?key)[\w\-]{0,40}\\?["']?\s*[:=]\s*)"""
    rf"""(\\?"(?:[^"\\]|\\.)*(?:"|$)|'[^']*(?:'|$)|(?:(?:{_SCHEMES})(?:\s*=\s*|\s+))?[^\r\n]+?(?=[\s,;&][\w.\-]{{1,40}}\s{{0,3}}=|[\r\n]|$))""",
    re.IGNORECASE,
)  # without quotes a value may have any sign in it, so it ends only at the next `name=` or the line's end
_JWT = re.compile(r"\beyJ[\w\-]{5,}\.[\w\-]+(?:\.[\w\-]*)?")
_IN_ADDRESS = re.compile(r"(://[^\s/:]{0,200}:)\S{1,400}@")  # to the last @: a password may hold @ and /
_QUERY = re.compile(r"\?[^\s'\"]+")
_BELOW_SHARE = re.compile(r"(\\{1,2}[^\\\s'\"]+\\[^\\'\"]+\\)[^'\"]+")


def mask(text: str) -> str:
    text = _PAIR.sub(lambda m: m[1] + HIDDEN, text)
    text = _SCHEME.sub(lambda m: f"{m[1]} {HIDDEN}", text)
    text = _JWT.sub(HIDDEN, text)
    return _IN_ADDRESS.sub(lambda m: f"{m[1]}{HIDDEN}@", text)


def visible(text: str) -> str:
    """Control, direction and line signs as they are spelled in code: they could forge a line or hide a text."""
    if text.isprintable():
        return text
    return "".join(
        c.encode("unicode_escape").decode()
        if unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp")
        else c
        for c in text
    )


def _plain(value: Any, depth: int = 0) -> Any:
    """A detail as JSON can hold it, with secrets masked and long texts cut."""
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, BaseException):
        return fault(value)
    if isinstance(value, dict) and depth < 5:
        return {
            mask(str(k)[:200]): HIDDEN if _SECRET_NAME.search(str(k)) else _plain(v, depth + 1)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple, set, frozenset)) and depth < 5:
        return [_plain(v, depth + 1) for v in list(value)[:200]]
    return mask(_text(str(value), LONGEST_VALUE))


def _text(value: str, longest: int) -> str:
    """SQLite and JSON take no lone surrogates, and a zero byte would end the text early."""
    value = value.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")
    return value if len(value) <= longest else value[: longest - 3] + "..."


@dataclass
class Entry:
    at: int
    level: int
    logger: str
    about: About
    message: str
    ms: float | None
    detail: dict[str, Any]

    def row(self) -> tuple[Any, ...]:
        area = _area(self.logger)
        detail = dict(self.detail)
        if area == "library":
            detail["logger"] = self.logger
        text = mask(_text(self.message, LONGEST_MESSAGE))
        name = self.about.site_name
        return (
            self.at,
            self.level,
            area,
            self.about.site_id,
            None if name is None else _text(name, 300),
            self.about.run_id,
            text,
            self.ms,
            json.dumps(_plain(detail), ensure_ascii=False),
        )


def _area(logger: str) -> str:
    if logger == ROOT:
        return "app"
    if not logger.startswith(f"{ROOT}."):
        return "library"
    name = logger.split(".")[1]
    name = OTHER_NAMES.get(name, name)
    return name if name in AREAS else "app"


def _severity(level: int) -> int:
    return min(max(level // 10 - 1, 0), 3)


class Collector(logging.Handler):
    """Hands records to the store. Only this app may log in detail: a library's detail can hold tokens."""

    def __init__(self, store: LogStore) -> None:
        super().__init__()
        self._store = store
        self._repeats: dict[tuple[str, str, About], tuple[float, int, Entry]] = {}

    def filter(self, record: logging.LogRecord) -> bool:
        if _own(record.name):
            return True
        return record.levelno >= logging.WARNING and not record.name.startswith("uvicorn.access")

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text, places = _message(record)
            detail = dict(getattr(record, "log_detail", None) or {})
            if places:
                detail["fault"] = places[0] if len(places) == 1 else places
            entry = Entry(
                at=int(record.created * 1000),
                level=_severity(record.levelno),
                logger=record.name,
                about=_about.get(),
                message=text,
                ms=getattr(record, "log_ms", None),
                detail=detail,
            )
        except Exception:  # noqa: BLE001 - a log entry must never stop the work it is about
            self._store.lose(1)
            return
        if _own(record.name) or not self._repeated(entry):
            self._store.add(entry)

    def _repeated(self, entry: Entry) -> bool:
        """Whether a library just said the same. A database that is away makes the pool say so all the time."""
        # Without the address in memory, which is another one for each broken connection
        key = (entry.logger, _ADDRESS.sub("", entry.message), entry.about)
        with self._store.lock:
            known = self._repeats.get(key)
            if known:
                self._repeats[key] = (known[0], known[1] + 1, entry)
            elif len(self._repeats) < MOST_REPEATS:
                self._repeats[key] = (time.monotonic(), 0, entry)
            return known is not None

    def repeats(self, everything: bool = False) -> list[Entry]:
        """One entry for what was left out, when its time is over."""
        now = time.monotonic()
        with self._store.lock:
            over = [k for k, v in self._repeats.items() if everything or now - v[0] >= REPEAT_SECONDS]
            found = [self._repeats.pop(key) for key in over]
        return [
            replace(last, message=f"{last.message} (repeated)", detail=last.detail | {"times": count})
            for _, count, last in found
            if count
        ]


def _own(logger: str) -> bool:
    return logger == ROOT or logger.startswith(f"{ROOT}.")


# Texts without values that the web server says as they are
_FIXED = (
    "Invalid HTTP request received.",
    "Unsupported upgrade request.",
    "Exception in ASGI application",
    "Application startup failed. Exiting.",
    "Application shutdown failed. Exiting.",
)
_ADDRESS = re.compile(r"\b0x[0-9a-fA-F]+")


def _message(record: logging.LogRecord) -> tuple[str, list[Place]]:
    """The text and the places of the errors in it. An error's own words are left out."""
    places: list[Place] = []

    def safe(value: Any) -> Any:
        if isinstance(value, BaseException):
            value = fault(value)
        if not isinstance(value, Place):
            return value
        places.append(value)
        return value.kind

    args = record.args
    args = {k: safe(v) for k, v in args.items()} if isinstance(args, dict) else tuple(map(safe, args or ()))
    text = str(safe(record.msg)).strip()
    if args:
        text = text % args
    elif not _own(record.name) and text not in _FIXED:
        # The library put its values in the text itself, for example what a server's script gave back
        text = f"{record.name}, {record.funcName} line {record.lineno}: message left out"
    if record.exc_info and record.exc_info[1]:
        places.append(fault(record.exc_info[1]))
    if not _own(record.name):  # a query and a folder in a share can hold a person's name
        text = _BELOW_SHARE.sub(r"\1...", _QUERY.sub("?...", text))
    return text.strip(), places


def without_query(record: logging.LogRecord) -> bool:
    """For the web server's own line of each request: what was searched for can be a person's name."""
    if isinstance(record.args, tuple):
        record.args = tuple(_QUERY.sub("?...", a) if isinstance(a, str) else a for a in record.args)
    return True


class MaskedFormatter(logging.Formatter):
    """For the container log, which gets the same filter. One line for each entry, with the places of errors."""

    def format(self, record: logging.LogRecord) -> str:
        text, places = _message(record)
        noted = (getattr(record, "log_detail", None) or {}).get("fault")
        said = dict.fromkeys([*places, *([noted] if noted else [])])
        shown = logging.makeLogRecord(record.__dict__)
        shown.msg = " | ".join([text, *map(str, said)])
        shown.args = shown.exc_info = shown.exc_text = shown.stack_info = None
        return visible(mask(super().format(shown)))


# The file ----------------------------------------------------------------------------
@dataclass(frozen=True)
class Limits:
    verbose: bool = True
    keep_days: int = 14
    max_bytes: int = 200 * 1024 * 1024


@dataclass(frozen=True)
class Filter:
    """What the page asks for. The level is that one and all above it."""

    level: str = "debug"
    area: str | None = None
    site_id: int | None = None
    run_id: str | None = None
    since: datetime | None = None
    until: datetime | None = None
    q: str = ""
    upto: int | None = None

    def where(self, with_level: bool = True) -> tuple[str, list[Any]]:
        parts: list[str] = []
        values: list[Any] = []

        def add(part: str, *found: Any) -> None:
            parts.append(part)
            values.extend(found)

        if with_level and self.level != LEVELS[0]:
            add("level >= ?", LEVELS.index(self.level))
        for name in ("area", "site_id", "run_id"):
            if getattr(self, name) is not None:
                add(f"{name} = ?", getattr(self, name))
        if self.since:
            add("at >= ?", _ms(self.since))
        if self.until:
            add("at <= ?", _ms(self.until))
        if self.upto is not None:
            add("id <= ?", self.upto)
        for word in self.q.split():
            add(*_has(word))
        return " AND ".join(parts) or "1", values


def _has(word: str) -> tuple[Any, ...]:
    """SQLite's LIKE ignores case for a-z only, so any other word goes through `has`, which is slower."""
    inside = json.dumps(word, ensure_ascii=False)[1:-1]  # as the detail's JSON spells it
    if word.isascii():
        test = "{} LIKE ? ESCAPE '!'"
        word, inside = _like(word), _like(inside)
    else:
        test = "has({}, ?)"
        word, inside = word.casefold(), inside.casefold()
    columns = ("message", "area", "ifnull(site_name, '')", "detail")
    return f"({' OR '.join(test.format(c) for c in columns)})", word, word, word, inside


def _like(word: str) -> str:
    return "%" + re.sub(r"([!%_])", r"!\1", word) + "%"


def _ms(at: datetime) -> int:
    at = at.replace(tzinfo=UTC) if at.tzinfo is None else at
    return int((at - datetime(1970, 1, 1, tzinfo=UTC)).total_seconds() * 1000)


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# Column names never come from the request's text, only from here
SORTS = {
    "at": "at",
    "level": "level",
    "area": "area",
    "site": "site_name COLLATE NOCASE",
    "message": "substr(message, 1, 200) COLLATE NOCASE",  # what the page shows; whole texts fill the disk
    "duration": "duration_ms",
}


def _order(sort: str, descending: bool) -> str:
    column, way = SORTS[sort], "DESC" if descending else "ASC"
    return f"{column} {way} NULLS LAST, id {way}"


ENDS = ("-wal", "-shm", "")  # the file itself last: its parts are of no use without it
_COLUMNS = "id, at, level, area, site_id, site_name, run_id, message, duration_ms, detail"


def _shown(row: sqlite3.Row) -> dict[str, Any]:
    return dict(row) | {
        "at": _iso(row["at"]),
        "level": LEVELS[row["level"]],
        "detail": json.loads(row["detail"]),
    }


class LogStore:
    """The file, its one writer thread and the logging handler. Never raises towards the code that logs."""

    def __init__(self, folder: Path, size: int = QUEUE) -> None:
        self.folder = folder
        self.path = folder / FILE
        self.limits = Limits()
        self.problem: str | None = None
        self.lost = 0  # since the start
        self._untold = 0  # lost, and not yet written down
        self.lock = threading.Lock()
        # Held while files are replaced, so that no reader joins an old file with the parts of a new one
        self._files = threading.RLock()
        self._checking = False
        self._queue: queue.Queue[Entry | Callable[[], None] | None] = queue.Queue(size)
        self._db: sqlite3.Connection | None = None
        self._next_try = 0.0
        self._next_care = math.inf  # nothing is removed before the saved limits are known
        self._thread = threading.Thread(target=self._work, name="log-writer", daemon=True)
        self._handler = Collector(self)
        self._attached: list[logging.Logger] = []
        self._level = logging.NOTSET
        self._closed = False

    # Start and end ------------------------------------------------------------
    def start(self) -> None:
        self._thread.start()
        own = logging.getLogger(ROOT)
        self._level = own.level
        own.setLevel(logging.DEBUG)
        # uvicorn's own records do not reach the root, so it needs the handler too
        web = logging.getLogger("uvicorn")
        self._attached = [logging.getLogger(), *([] if web.propagate else [web])]
        for logger in self._attached:
            logger.addHandler(self._handler)

    def close(self, seconds: float = 5) -> None:
        """Writes what still waits, then stops."""
        if self._closed:
            return
        self._closed = True
        for logger in self._attached:
            logger.removeHandler(self._handler)
        logging.getLogger(ROOT).setLevel(self._level)
        if not self._thread.is_alive():
            return
        try:
            self._queue.put(None, timeout=seconds)
        except queue.Full:
            return
        self._thread.join(seconds)

    def configure(self, verbose: bool, keep_days: int, max_mb: float) -> None:
        """Takes effect at once."""
        self.limits = Limits(verbose, keep_days, int(max_mb * 1024 * 1024))
        self._next_care = 0.0
        if not self._closed:
            logging.getLogger(ROOT).setLevel(logging.DEBUG if verbose else logging.INFO)
        try:
            self._queue.put_nowait(self._care_if_due)  # wakes the writer
        except queue.Full:
            pass  # it is awake

    # Taking entries --------------------------------------------------------------
    def add(self, entry: Entry) -> None:
        try:
            self._queue.put_nowait(entry)
        except queue.Full:
            self.lose(1)

    def lose(self, count: int) -> None:
        with self.lock:
            self.lost += count
            self._untold += count

    def flush(self, seconds: float = 10) -> None:
        """Waits until everything logged so far is in the file."""
        self._ask(lambda: None, seconds)

    def _ask[R](self, work: Callable[[], R], seconds: float = 30) -> R:
        """Runs `work` in the writer thread, which alone changes the file."""
        answer: Future[R] = Future()

        def do() -> None:
            if not answer.set_running_or_notify_cancel():
                return  # nobody waits for it any more
            try:
                answer.set_result(work())
            except Exception as err:  # noqa: BLE001 - it belongs to the one who asked, not to the writer
                answer.set_exception(err)

        busy = Unavailable("The log is busy. Try again in a minute.")
        try:
            self._queue.put(do, timeout=seconds)
        except queue.Full:
            raise busy from None
        # What has begun is waited for: to call it failed would be wrong
        if wait([answer], seconds).not_done and answer.cancel():
            raise busy
        try:
            return answer.result()
        except (sqlite3.Error, OSError) as err:
            raise Unavailable(_problem(err)) from None

    # The writer thread --------------------------------------------------------------
    def _work(self) -> None:
        while True:
            self._care_if_due()
            self._write(self._handler.repeats())
            try:
                first = self._queue.get(timeout=5)
            except queue.Empty:
                continue
            batch, entries = [first], []
            while len(batch) < BATCH:
                try:
                    batch.append(self._queue.get_nowait())
                except queue.Empty:
                    break
            for item in batch:
                if isinstance(item, Entry):
                    entries.append(item)
                    continue
                self._write(entries)
                entries = []
                if item is None:
                    self._write(self._handler.repeats(everything=True))
                    self._stop()
                    return
                item()
            self._write(entries)

    def _stop(self) -> None:
        if self._db:
            try:
                self._db.close()
            except sqlite3.Error:
                pass
            self._db = None

    def _opened(self) -> sqlite3.Connection | None:
        if self._db is None and time.monotonic() >= self._next_try:
            self._next_try = time.monotonic() + RETRY_SECONDS
            try:
                self._db = self._open()
                self.problem = None
            except (sqlite3.Error, OSError) as err:
                self.problem = _problem(err)
        return self._db

    def _open(self) -> sqlite3.Connection:
        self.folder.mkdir(parents=True, exist_ok=True)
        with self._files:  # a reader would find a new file without its table
            try:
                return _connect(self.path)
            except sqlite3.DatabaseError as err:
                if not _damaged(err):
                    raise
            self._set_aside()
            return _connect(self.path)

    def _set_aside(self) -> None:
        """Keeps the damaged file, but only the latest one, so that they never fill the disk."""
        name = f"{DAMAGED}{datetime.now(UTC):%Y%m%d-%H%M%S}-{FILE}"
        with self._files:
            self._remove_damaged()
            for end in ENDS:
                part = self.path.with_name(FILE + end)
                if part.exists():
                    part.replace(self.folder / (name + end))
        self._say("The log file was damaged. It was set aside and a new one was begun.", file=name)

    def _say(self, message: str, **detail: Any) -> None:
        self.add(Entry(int(time.time() * 1000), 2, ROOT, About(), message, None, detail))

    def _damaged_files(self) -> list[Path]:
        return list(self.folder.glob(f"{DAMAGED}*"))

    def _remove_damaged(self) -> None:
        for old in self._damaged_files():
            old.unlink(missing_ok=True)

    def _begin_anew(self, after: int, kept: list[Any] | None = None) -> None:
        """An empty file in place of the old one. It is quick for any size and needs no room on the disk.

        A download that is under way still reads the old one to its end.
        """
        with self._files:
            self._stop()
            self._next_try = 0.0
            self._remove_damaged()
            for end in ENDS:
                self.path.with_name(FILE + end).unlink(missing_ok=True)
            db = _connect(self.path)
            self._db = db
        with db:
            # Numbers go on, as an open page asks for the entries up to one of them
            db.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('entries', ?)", (after,))
            marks = ", ".join("?" * len(_COLUMNS.split(",")))
            db.executemany(f"INSERT INTO entries ({_COLUMNS}) VALUES ({marks})", kept or [])  # noqa: S608
        self.problem = None

    def _check(self) -> None:
        """After a reader met damage, which the writer would not notice until it came to the same place."""
        try:
            self._stop()  # the open connection remembers sound pages
            self._next_try = 0.0
            db = self._opened()
            if db and db.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                raise _Damaged("damaged")
        except (sqlite3.Error, OSError) as err:
            self._failed(err)
        finally:
            self._checking = False

    def _write(self, entries: list[Entry]) -> None:
        db = self._opened() if entries else None
        if not entries:
            return
        if db is None:
            self.lose(len(entries))
            return
        rows = []
        for entry in entries:
            try:
                rows.append(entry.row())
            except Exception:  # noqa: BLE001 - one odd entry must not cost the others
                self.lose(1)
        with self.lock:
            untold, self._untold = self._untold, 0
        if untold:
            text = f"{untold} log entries were lost, because they came too fast or could not be stored"
            now = int(time.time() * 1000)
            rows.append(Entry(now, 2, ROOT, About(), text, None, {"lost": untold}).row())
        try:
            with db:
                db.executemany(_INSERT, rows)
            self.problem = None
        except (sqlite3.Error, OSError) as err:
            self.lose(len(entries))
            with self.lock:
                self._untold += untold
            self._failed(err)

    def _failed(self, err: Exception) -> None:
        self.problem = _problem(err)
        if _damaged(err):
            self._stop()  # the next try finds the damage and sets the file aside
            self._next_try = 0.0
            try:
                self._set_aside()
            except OSError as other:
                self.problem = _problem(other)

    # Clean-up ----------------------------------------------------------------------------
    def _care_if_due(self) -> None:
        if time.monotonic() >= self._next_care:
            self._care()

    def _care(self) -> None:
        """Removes what is too old or too much, the oldest first, and gives the space back."""
        self._next_care = time.monotonic() + CARE_SECONDS
        db = self._opened()
        if db is None:
            return
        try:
            self._care_for_damaged(_used(db))
            try:
                self._tidy(db)
            except sqlite3.OperationalError as err:
                if not _full(err):
                    raise
                self._tidy_full_disk(db)
        except (sqlite3.Error, OSError) as err:
            self._failed(err)

    def _oldest(self) -> int:
        return int(time.time() * 1000) - self.limits.keep_days * DAY_MS

    def _tidy(self, db: sqlite3.Connection) -> None:
        with db:
            gone = db.execute("DELETE FROM entries WHERE at < ?", (self._oldest(),)).rowcount
        gone += self._shrink(db)
        if gone:
            db.execute("PRAGMA incremental_vacuum").fetchall()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()

    def _tidy_full_disk(self, db: sqlite3.Connection) -> None:
        """A deletion needs room of its own first. So: small parts, and the room given back after each."""
        end = time.monotonic() + FULL_DISK_SECONDS
        try:
            while time.monotonic() < end:
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
                cut = LARGEST if _used(db) > self.limits.max_bytes else self._oldest()
                with db:
                    gone = db.execute(
                        "DELETE FROM entries WHERE id IN (SELECT id FROM entries WHERE at < ? ORDER BY id LIMIT ?)",
                        (cut, SMALL_PART),
                    ).rowcount
                if not gone:
                    break
                db.execute(f"PRAGMA incremental_vacuum({4 * SMALL_PART})").fetchall()
        except sqlite3.OperationalError as err:
            if not _full(err):
                raise
            self._begin_anew(_last_given(db))
            self._say("The disk was full, so the old log was deleted and a new one was begun.")

    def _care_for_damaged(self, used: int) -> None:
        """A file that was set aside is as old as its last entry, and counts towards the size."""
        states = [part.stat() for part in self._damaged_files()]
        too_old = any(state.st_mtime * 1000 < self._oldest() for state in states)
        if too_old or used + sum(state.st_size for state in states) > self.limits.max_bytes:
            self._remove_damaged()

    def _shrink(self, db: sqlite3.Connection) -> int:
        gone = 0
        for _ in range(20):
            used = _used(db)
            if used <= self.limits.max_bytes:
                break
            count = db.execute("SELECT count(*) FROM entries").fetchone()[0]
            if not count:
                break
            # Down to nine tenths, so that this is not needed again at once
            extra = min(count, math.ceil(count * (1 - 0.9 * self.limits.max_bytes / used)))
            with db:
                gone += db.execute(
                    "DELETE FROM entries WHERE id IN (SELECT id FROM entries ORDER BY id LIMIT ?)", (extra,)
                ).rowcount
        return gone

    def clear(self, upto: int) -> None:
        """Removes every entry up to this one for good, and a damaged file that was set aside."""

        def work() -> None:
            last, kept = upto, []
            if db := self._opened():
                try:
                    kept = db.execute(
                        f"SELECT {_COLUMNS} FROM entries WHERE id > ? ORDER BY id",  # noqa: S608
                        (upto,),
                    ).fetchall()
                    last = _last_given(db)
                except sqlite3.Error:
                    kept = []  # a damaged log can be cleared too
            self._begin_anew(max(upto, last), kept)

        self._ask(work)

    # Reading -----------------------------------------------------------------------------
    @contextmanager
    def _reading(self) -> Iterator[sqlite3.Connection]:
        """One unchanging view of the file. Separate from the writer, so neither waits for the other."""
        try:
            with closing(self._reader()) as db:  # which also ends the view
                yield db
        except sqlite3.Error as err:
            if _damaged(err) and not self._checking:
                self._checking = True
                try:
                    self._queue.put_nowait(self._check)
                except queue.Full:
                    self._checking = False
            raise Unavailable(_problem(err, NOT_READ)) from None

    def _reader(self) -> sqlite3.Connection:
        with self._files:
            if not self.path.is_file():
                raise Unavailable(self.problem or NOT_STORED)
            # Another thread may take over the reading of a download
            db = sqlite3.connect(
                f"{self.path.absolute().as_uri()}?mode=ro", uri=True, timeout=10, check_same_thread=False
            )
            try:
                db.row_factory = sqlite3.Row
                db.create_function("has", 2, lambda text, word: word in text.casefold(), deterministic=True)
                db.execute("BEGIN")
                db.execute("SELECT 1 FROM entries LIMIT 1").fetchall()  # only this opens all the parts
            except BaseException:
                db.close()
                raise
            return db

    def page(
        self, wanted: Filter, sort: str = "at", descending: bool = True, limit: int = 100, offset: int = 0
    ) -> dict[str, Any]:
        """The rows, how many match, and the state of the store."""
        found: dict[str, Any] = {"rows": [], "total": 0, "upto": 0, "counts": dict.fromkeys(LEVELS, 0)}
        entries, oldest = 0, None
        problem = None
        try:
            with self._reading() as db:
                last = db.execute("SELECT max(id) FROM entries").fetchone()[0] or 0
                wanted = replace(wanted, upto=last if wanted.upto is None else wanted.upto)
                where, values = wanted.where(with_level=False)
                counts = db.execute(
                    f"SELECT level, count(*) FROM entries WHERE {where} GROUP BY level",  # noqa: S608
                    values,
                )
                found["counts"] |= {LEVELS[level]: count for level, count in counts}
                found["upto"] = wanted.upto
                found["total"] = sum(found["counts"][name] for name in LEVELS[LEVELS.index(wanted.level) :])
                order = self._select(db, wanted, sort, descending, limit, offset)
                found["rows"] = list(_rows(db, [row[0] for row in order]))
                entries = db.execute("SELECT count(*) FROM entries").fetchone()[0]
                oldest = db.execute("SELECT min(at) FROM entries").fetchone()[0]
        except Unavailable as err:
            problem = str(err)
        problem = self.problem or problem
        return found | {
            "stored": {
                "ok": problem is None,
                "problem": problem,
                "entries": entries,
                "bytes": self._bytes(),
                "oldest": None if oldest is None else _iso(oldest),
                "verbose": self.limits.verbose,
                "lost": self.lost,
            }
        }

    @staticmethod
    def _select(
        db: sqlite3.Connection,
        wanted: Filter,
        sort: str,
        descending: bool,
        limit: int = -1,
        offset: int = 0,
    ) -> sqlite3.Cursor:
        """Only the numbers, in order: to sort whole rows would need as much room as the log itself."""
        where, values = wanted.where()
        return db.execute(
            f"SELECT id FROM entries WHERE {where}"  # noqa: S608 - fixed names, values apart
            f" ORDER BY {_order(sort, descending)} LIMIT ? OFFSET ?",
            [*values, limit, offset],
        )

    def every(self, wanted: Filter, sort: str = "at", descending: bool = True) -> Iterator[dict[str, Any]]:
        """All matching rows, one at a time, for a download."""
        with self._reading() as db:
            order = self._select(db, wanted, sort, descending)
            while part := [row[0] for row in order.fetchmany(BATCH)]:
                yield from _rows(db, part)

    def last(self) -> tuple[int, int]:
        """(number of the newest entry, how many entries there are)"""
        with self._reading() as db:
            row = db.execute("SELECT ifnull(max(id), 0), count(*) FROM entries").fetchone()
            return row[0], row[1]

    def _bytes(self) -> int:
        total = 0
        for part in (self.path, self.path.with_name(f"{FILE}-wal"), *self._damaged_files()):
            try:
                total += part.stat().st_size
            except OSError:
                continue
        return total


def _rows(db: sqlite3.Connection, numbers: list[int]) -> Iterator[dict[str, Any]]:
    """The entries with these numbers, in this order."""
    marks = ", ".join("?" * len(numbers))
    found = db.execute(f"SELECT {_COLUMNS} FROM entries WHERE id IN ({marks})", numbers)  # noqa: S608
    rows = {row["id"]: row for row in found}
    for number in numbers:
        yield _shown(rows[number])


def _last_given(db: sqlite3.Connection) -> int:
    """The newest number that was ever used, also when its entry is gone."""
    row = db.execute("SELECT seq FROM sqlite_sequence WHERE name = 'entries'").fetchone()
    return row[0] if row else 0


def _connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=10, check_same_thread=False)
    try:
        db.execute(
            "PRAGMA auto_vacuum = INCREMENTAL"
        )  # only takes effect in a new file, before anything else
        db.execute("PRAGMA journal_mode = WAL").fetchall()
        db.execute("PRAGMA synchronous = NORMAL")
        db.execute("PRAGMA secure_delete = ON")
        db.execute("PRAGMA journal_size_limit = 8388608").fetchall()
        db.executescript(_SCHEMA)
        if path.stat().st_size <= CHECKED_WHOLE:
            found = db.execute("PRAGMA quick_check(1)").fetchone()[0]
            if found != "ok":
                raise _Damaged("damaged")
        db.execute(f"SELECT {_COLUMNS} FROM entries ORDER BY id DESC LIMIT 1").fetchall()  # noqa: S608
    except BaseException:
        db.close()
        raise
    return db


class _Damaged(sqlite3.DatabaseError):
    """The file's own check found a fault."""


def _damaged(err: Exception) -> bool:
    name = getattr(err, "sqlite_errorname", "") or ""
    return isinstance(err, _Damaged) or name.startswith(("SQLITE_CORRUPT", "SQLITE_NOTADB"))


def _full(err: Exception) -> bool:
    return (getattr(err, "sqlite_errorname", "") or "").startswith("SQLITE_FULL")


def _problem(err: Exception, what: str = NOT_STORED) -> str:
    name = getattr(err, "sqlite_errorname", "") or ""
    reading = what == NOT_READ
    if _full(err):
        return f"{what}: " + ("there is no room to sort so many" if reading else "the disk is full")
    if isinstance(err, OSError) or name.startswith(("SQLITE_CANTOPEN", "SQLITE_READONLY", "SQLITE_PERM")):
        return f"{what}: the log folder cannot be " + ("read" if reading else "written")
    if _damaged(err):
        return f"{what}: the log file is damaged"
    return f"{what}: {name or type(err).__name__}"


def _used(db: sqlite3.Connection) -> int:
    pages = db.execute("PRAGMA page_count").fetchone()[0] - db.execute("PRAGMA freelist_count").fetchone()[0]
    return pages * db.execute("PRAGMA page_size").fetchone()[0]
