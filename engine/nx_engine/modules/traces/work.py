"""Long work in threads of the engine. A job follows each of them, see ``tasks.py``."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from contextvars import copy_context
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from nx_engine.contracts.llm import CancelToken


class TraceWorkState(StrEnum):
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True, kw_only=True)
class HowFar:
    done: int
    total: int
    is_over: bool


class Followed(Protocol):
    """One kind of work, as its job sees it."""

    def begin(self, work_id: str, /) -> None:
        """Starts the work, or goes on where it was saved last."""
        ...

    def how_far(self, work_id: str, /) -> HowFar:
        """Raises what ended the work."""
        ...

    def halt(self, work_id: str, /) -> None: ...

    def end(
        self,
        work_id: str,
        /,
        state: TraceWorkState,
        problem: str | None = None,
        next_step: str | None = None,
    ) -> Mapping[str, Any]:
        """Notes how it ended, once. Gives a few numbers for the list of jobs."""
        ...

    def close(self) -> None: ...


class _Work:
    def __init__(self) -> None:
        self.cancel = CancelToken()
        self.over = threading.Event()
        self.error: BaseException | None = None


class Works:
    """The threads of one kind of work, by the ID of the work."""

    def __init__(self, name: str) -> None:
        self._name = name
        self._works: dict[str, _Work] = {}
        self._lock = threading.Lock()

    def begin(self, work_id: str, run: Callable[[str, CancelToken], None]) -> None:
        """Does nothing while it runs already."""
        with self._lock:
            before = self._works.get(work_id)
            if before is not None and not (before.over.is_set() or before.cancel.cancelled):
                return
            work = self._works[work_id] = _Work()
        # The person who started it stays the one who acts.
        context = copy_context()
        threading.Thread(
            target=lambda: context.run(self._follow, work_id, run, work, before),
            name=self._name,
            daemon=True,
        ).start()

    def is_over(self, work_id: str) -> bool:
        """Raises what ended it."""
        work = self._works.get(work_id)
        if work is None:
            return True
        if work.over.is_set() and work.error is not None:
            raise work.error
        return work.over.is_set()

    def halt(self, work_id: str, *, wait_seconds: float = 0.0) -> None:
        if (work := self._works.get(work_id)) is not None:
            work.cancel.cancel()
            work.over.wait(wait_seconds)

    def drop(self, work_id: str) -> None:
        self.halt(work_id)
        self._works.pop(work_id, None)

    def close(self) -> None:
        for work_id in list(self._works):
            self.halt(work_id, wait_seconds=5.0)

    @staticmethod
    def _follow(
        work_id: str, run: Callable[[str, CancelToken], None], work: _Work, before: _Work | None
    ) -> None:
        if before is not None:
            before.over.wait()  # It was told to stop, and still saves what it has.
        try:
            run(work_id, work.cancel)
        except BaseException as error:
            work.error = error
        finally:
            work.over.set()
