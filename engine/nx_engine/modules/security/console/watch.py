"""Asks each part of the app how it is, and remembers its last problem.

A part that hangs must not stop the others, so each has a thread of its own and a time limit. The
answers stay in memory, with their age. When a part stops working or works again, the activity log
gets an entry, so the last problem is also known after a restart, and a SIEM can hear of it.
"""

from __future__ import annotations

import contextvars
import logging
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from typing import Final

from nx_engine.contracts.security import SecurityError
from nx_engine.core.errors import AppError
from nx_engine.core.registry import ModuleNotAvailableError
from nx_engine.core.types import utc_now

_log = logging.getLogger(__name__)

TIME_LIMIT: Final = 10.0
"""Seconds that a part has for its answer (proposed)."""
EVERY: Final = 30.0
"""Seconds between two rounds, so that a problem shows up within a minute (proposed)."""


class PartState(StrEnum):
    WORKS = "works"
    CARE = "care"
    """It works, and somebody should look at it soon."""
    BROKEN = "broken"
    OFF = "off"
    """Switched off on purpose, or not needed here."""
    NO_ANSWER = "no_answer"


@dataclass(frozen=True, slots=True)
class Answer:
    """What a part says about itself. No name of a document, a project or a person."""

    state: PartState
    says: str
    next_step: str | None = None


@dataclass(frozen=True, slots=True)
class Check:
    id: str
    title: str
    ask: Callable[[], Answer]


@dataclass(frozen=True, slots=True)
class Problem:
    at: datetime
    says: str
    next_step: str | None


@dataclass(slots=True)
class Part:
    check: Check
    answer: Answer | None = None
    """None until the first answer."""
    at: datetime | None = None
    """When it answered last."""
    last_problem: Problem | None = None
    asking_since: float | None = None
    done: threading.Event = field(default_factory=threading.Event)


type Tell = Callable[[Part, Answer], None]
"""Called when a part changed between working and not working."""

_NOT_WORKING: Final = frozenset({PartState.BROKEN, PartState.NO_ANSWER})


class Watch:
    def __init__(
        self,
        checks: Sequence[Check],
        *,
        tell: Tell = lambda part, answer: None,
        after: Callable[[], None] = lambda: None,
        now: Callable[[], datetime] = utc_now,
        time_limit: float = TIME_LIMIT,
    ) -> None:
        self._parts = [Part(check) for check in checks]
        self._tell = tell
        self._after = after
        self._now = now
        self._time_limit = time_limit
        self._lock = threading.Lock()
        self._asked = float("-inf")
        self._stop = threading.Event()

    def parts(self) -> list[Part]:
        with self._lock:
            return [replace(part) for part in self._parts]

    def ask(self) -> None:
        """Ask all parts now, and wait for them, but not longer than the time limit."""
        self._asked = time.monotonic()
        for part in self._parts:
            self._start(part)
        until = self._asked + self._time_limit
        for part in self._parts:
            if not part.done.wait(max(0.0, until - time.monotonic())):
                self._note(part, _no_answer(self._time_limit), answered=False)
        if self._stop.is_set():
            return
        try:
            self._after()
        except Exception as error:  # a full disk, for example, which the parts say themselves
            _log.warning("The state was not written down: %s", type(error).__name__)

    def ask_if_old(self, *, wait: float = 1.0) -> None:
        """Ask again when the answers are old, but do not make the screen wait for a part that
        hangs. It gets the last answers with their age, and the new ones a moment later."""
        if time.monotonic() - self._asked < EVERY:
            return
        asking = threading.Thread(target=self.ask, name="console", daemon=True)
        asking.start()
        asking.join(wait)

    def start(self) -> None:
        """Ask again and again, until `stop`."""
        threading.Thread(target=self._run, name="console", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            self.ask()
            self._stop.wait(EVERY)

    def _start(self, part: Part) -> None:
        with self._lock:
            if part.asking_since is not None:
                return  # it still hangs, and a second question would hang too
            part.asking_since = time.monotonic()
            part.done.clear()
        # An empty context: the app itself asks, so the numbers are about all projects.
        run = contextvars.Context().run
        threading.Thread(target=run, args=(self._ask, part), name="console", daemon=True).start()

    def _ask(self, part: Part) -> None:
        try:
            answer = part.check.ask()
        except ModuleNotAvailableError as error:
            answer = Answer(PartState.OFF, error.detail, error.next_step)
        except Exception as error:
            answer = _broken(error)
            if not isinstance(error, (AppError, SecurityError)):
                _log.exception("The state of %s could not be found out", part.check.id)
        finally:
            with self._lock:
                part.asking_since = None
        if not self._stop.is_set():
            self._note(part, answer)
        part.done.set()

    def _note(self, part: Part, answer: Answer, *, answered: bool = True) -> None:
        with self._lock:
            before, part.answer = part.answer, answer
            if answered:
                part.at = self._now()
            is_broken = answer.state in _NOT_WORKING
            if is_broken:
                part.last_problem = Problem(self._now(), answer.says, answer.next_step)
            was_broken = before is not None and before.state in _NOT_WORKING
            copy = replace(part)
        if is_broken != was_broken:
            try:
                self._tell(copy, answer)
            except Exception as error:  # the log may be what is broken
                _log.warning("The change was not written down: %s", type(error).__name__)


def _broken(error: Exception) -> Answer:
    if isinstance(error, SecurityError) or (
        isinstance(error, AppError) and error.code.startswith("core.")
    ):
        # These speak of the database, the disk and the secret store.
        return Answer(PartState.BROKEN, error.detail, error.next_step)
    if isinstance(error, AppError):
        # An error of another module may name a document, and an admin does not see those.
        return Answer(
            PartState.BROKEN,
            f"{error.title} ({error.code}).",
            "Open the screen of this part. It says more to people who may see it.",
        )
    return Answer(
        PartState.BROKEN,
        f"The app could not find out how this part is ({type(error).__name__}).",
        "Look at the log of the engine. It has the whole error.",
    )


def _no_answer(seconds: float) -> Answer:
    return Answer(
        PartState.NO_ANSWER,
        f"No answer in {seconds:.0f} seconds.",
        "Wait a minute. When this stays, restart the engine.",
    )
