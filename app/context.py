"""What a collector is given. Collectors report through it and never touch the database or rules."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Protocol, TypeVar

from app.logs import carry
from app.models import (
    Cancelled,
    CloudCredential,
    Observation,
    RecordKind,
    RemoteError,
    Site,
    WindowsCredential,
)

T = TypeVar("T")
R = TypeVar("R")


class Sink(Protocol):
    def observation(self, obs: Observation) -> None: ...
    def record(self, kind: RecordKind, data: dict[str, Any]) -> None: ...
    def progress(self, text: str) -> None: ...


class RemotePowerShell(Protocol):
    def run(
        self, host: str, script: str, params: dict[str, Any] | None = None, timeout: int = 60
    ) -> list[dict[str, Any]]:
        """Run app/remote/<script>.ps1 on host. Returns its JSON lines. Raises RemoteError."""
        ...


class Context:
    def __init__(
        self,
        site: Site,
        sink: Sink,
        ps: RemotePowerShell,
        windows: WindowsCredential | None = None,
        cloud: CloudCredential | None = None,
        cancel: threading.Event | None = None,
        workers: int = 8,
    ) -> None:
        self.site = site
        self.ps = ps
        self.windows = windows
        self.cloud = cloud
        self.workers = workers
        # {(root_path, folder): (bytes, when)} from earlier runs; None when it was not loaded.
        self.previous_profiles: dict[tuple[str, str], tuple[int, Any]] | None = None
        self._sink = sink
        self._cancel = cancel or threading.Event()
        self._cache: dict[str, Any] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._lock = threading.Lock()

    # Reporting -------------------------------------------------------------
    def observe(self, check: str, entity: str, value: Any) -> None:
        """A value was read. None means nothing was there to read: report failed() or na() instead."""
        if value is None:
            self.failed(check, entity, "The server returned no value")
            return
        self._sink.observation(Observation(check, entity, "ok", value))

    def failed(self, check: str | Iterable[str], entity: str, reason: str | Exception) -> None:
        for one in [check] if isinstance(check, str) else check:
            self._sink.observation(Observation(one, entity, "failed", None, str(reason)))

    def na(self, check: str | Iterable[str], entity: str, reason: str) -> None:
        for one in [check] if isinstance(check, str) else check:
            self._sink.observation(Observation(one, entity, "not_applicable", None, reason))

    def record(self, kind: RecordKind, data: dict[str, Any]) -> None:
        self._sink.record(kind, data)

    def progress(self, text: str) -> None:
        self.check_cancelled()
        self._sink.progress(text)

    # Control ---------------------------------------------------------------
    def check_cancelled(self) -> None:
        if self._cancel.is_set():
            raise Cancelled

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def map(self, fn: Callable[[T], R], items: Iterable[T]) -> list[tuple[T, R | RemoteError]]:
        """Run fn for each item, a few at a time. A RemoteError is returned beside its item, not raised."""

        def one(item: T) -> R | RemoteError:
            self.check_cancelled()
            try:
                return fn(item)
            except RemoteError as err:
                return err

        results: list[tuple[T, R | RemoteError]] = []
        pool = ThreadPoolExecutor(max_workers=self.workers)
        try:
            futures = {pool.submit(carry(one), item): item for item in items}
            for future in as_completed(futures):
                self.check_cancelled()
                results.append((futures[future], future.result()))
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
        return results

    def cached(self, key: str, fn: Callable[[], T]) -> T:
        """Read something once per run, e.g. the machine list. A RemoteError is remembered and raised again."""
        with self._lock:
            lock = self._locks.setdefault(key, threading.Lock())
        with lock:
            if key not in self._cache:
                try:
                    self._cache[key] = fn()
                except RemoteError as err:
                    self._cache[key] = err
            value = self._cache[key]
        if isinstance(value, RemoteError):
            raise value
        return value

    def threshold(self, name: str, default: Any) -> Any:
        value = self.site.thresholds.get(name)
        return default if value is None else value
