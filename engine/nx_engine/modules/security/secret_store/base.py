"""What a secret store has to do, and the guard that keeps the app from hanging.

A store holds text under a key. It knows nothing about workspaces, labels or
damaged values: `service.py` adds those.
"""

from __future__ import annotations

import queue
import threading
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeoutError
from typing import Any, Protocol

from nx_engine.contracts.security import (
    SecretStoreLockedError,
    SecretStoreState,
    SecretStoreStatus,
)

APP_NAME = "Nx FineTuningApp"


class OsStore(Protocol):
    """Raises SecretStoreLockedError and SecretStoreUnavailableError, and nothing else
    that a user has to understand."""

    @property
    def name(self) -> str: ...

    @property
    def max_length(self) -> int | None:
        """The longest text that fits in one item. None when there is no such limit."""
        ...

    def status(self) -> SecretStoreStatus:
        """Never asks the user anything."""
        ...

    def read(self, key: str) -> str | None: ...

    def write(self, key: str, value: str) -> None: ...

    def remove(self, key: str) -> None:
        """Nothing happens when the key is not there."""
        ...

    def unlock(self) -> None:
        """May show a window of the operating system and wait for the user."""
        ...


class GuardedStore:
    """Runs each call in one thread of its own, with a time limit.

    A store can stop and wait: for a window that asks for a password, or for a
    service that does not answer. The app then says so, instead of hanging. While
    one call waits, the next ones get the same answer at once.
    """

    def __init__(
        self,
        store: OsStore,
        *,
        time_limit: float = 5.0,
        unlock_time_limit: float = 120.0,
    ) -> None:
        self._store = store
        self._time_limit = time_limit
        self._unlock_time_limit = unlock_time_limit
        self._calls: queue.SimpleQueue[tuple[Callable[[], Any], Future[Any]]] = queue.SimpleQueue()
        self._waiting: Future[Any] | None = None
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    @property
    def name(self) -> str:
        return self._store.name

    @property
    def max_length(self) -> int | None:
        return self._store.max_length

    def status(self) -> SecretStoreStatus:
        try:
            return self._run(self._store.status, self._time_limit)
        except SecretStoreLockedError as error:
            return SecretStoreStatus(
                state=SecretStoreState.LOCKED,
                name=self.name,
                reason=error.detail,
                next_step=error.next_step,
            )

    def read(self, key: str) -> str | None:
        return self._run(lambda: self._store.read(key), self._time_limit)

    def write(self, key: str, value: str) -> None:
        self._run(lambda: self._store.write(key, value), self._time_limit)

    def remove(self, key: str) -> None:
        self._run(lambda: self._store.remove(key), self._time_limit)

    def unlock(self) -> None:
        self._run(self._store.unlock, self._unlock_time_limit)

    def _run[T](self, call: Callable[[], T], time_limit: float) -> T:
        future: Future[T] = Future()
        with self._lock:
            if self._waiting is not None and not self._waiting.done():
                raise self._still_waiting()
            self._waiting = None
            if self._thread is None:
                self._thread = threading.Thread(target=self._work, name="secret-store", daemon=True)
                self._thread.start()
            self._calls.put((call, future))
        try:
            return future.result(time_limit)
        except FutureTimeoutError:
            if future.done():  # the call itself raised a TimeoutError
                raise
            self._waiting = future
            raise self._still_waiting() from None

    def _still_waiting(self) -> SecretStoreLockedError:
        return SecretStoreLockedError(
            f"{self.name} does not answer. It may be waiting for you.",
            next_step=(
                "Look for a window that asks for your password, also behind other windows. "
                "Answer it, then try again."
            ),
        )

    def _work(self) -> None:
        while True:
            call, future = self._calls.get()
            try:
                future.set_result(call())
            except BaseException as error:
                future.set_exception(error)
