"""Asks the key service of the customer every minute whether this server may go on reading (ADM-5, NFR-11).

    yes        all goes on
    no         the key is gone from memory at once: no file and no password can be read, and work stops
    no answer  the server goes on for ten minutes with the key in its memory, and then it stops as well

When the service says yes again, everything goes on by itself.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final

from nx_engine.contracts.security import (
    THE_APP,
    AuditCategory,
    AuditResult,
    SecurityError,
    ServerKeyLockedError,
    VaultUnavailableError,
)
from nx_engine.core import events
from nx_engine.core.types import utc_now
from nx_engine.modules.security.alerts.service import Alerts
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.encryption import server_key
from nx_engine.modules.security.encryption.held import HeldKey
from nx_engine.modules.security.encryption.server_key import Master, Opened
from nx_engine.modules.security.key_service.work import Work
from nx_engine.modules.security.models import Sessions

_log = logging.getLogger(__name__)

EVERY: Final = 60.0
"""Seconds between two questions (proposed)."""
GOES_ON: Final = 600.0
"""Seconds for which the server goes on when the key service does not answer (proposed)."""
AGAIN: Final = 10.0
"""Seconds between two questions while something is wrong (proposed)."""
TOPIC: Final = "security.server_key"
"""Data: `locked`, true or false. For whatever keeps readable data in its memory."""


class KeyState(StrEnum):
    WORKS = "works"
    NO_ANSWER = "no_answer"
    LOCKED = "locked"


@dataclass(frozen=True, slots=True, kw_only=True)
class KeyReport:
    state: KeyState
    name: str
    last_yes_at: datetime
    asked_at: datetime
    locks_at: datetime | None
    """Without an answer, the server locks its data at this time."""
    locked_at: datetime | None
    problem: str | None
    next_step: str | None
    not_changed: str | None
    """Why a new key that the admin has entered does not count yet."""


class KeyKeeper:
    def __init__(
        self,
        sessions: Sessions,
        audit: AuditService,
        alerts: Alerts,
        held: HeldKey,
        opened: Opened,
        *,
        work: Work,
        forget: Callable[[], None] = lambda: None,
        now: Callable[[], datetime] = utc_now,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`forget` empties what else is in memory and came out of the secret store."""
        self._sessions = sessions
        self._audit = audit
        self._alerts = alerts
        self._held = held
        self._by = opened.by
        self._box = server_key.saved_box(sessions)
        """Kept here, so that a database that does not answer is not taken for a key service that says no."""
        self._not_changed = opened.not_changed
        self._work = work
        self._forget = forget
        self._now = now
        self._clock = clock
        self._lock = threading.RLock()
        self._yes = clock()
        self._last_yes_at = self._asked_at = now()
        self._no_answer: SecurityError | None = None
        self._changes = threading.Lock()
        self._work_is_stopped = True
        """At first, because the engine may have ended while the key was locked."""

    # -- for the thread ----------------------------------------------------------------------------- #

    def round(self) -> float:
        """Ask once, and return in how many seconds to ask again."""
        state = self.ask().state
        return EVERY if state is KeyState.WORKS else AGAIN

    # -- for the screen and the thread -------------------------------------------------------------- #

    def ask(self) -> KeyReport:
        """Ask the key service now."""
        with self._lock:
            self._asked_at = self._now()
            try:
                key = server_key.read_box(self._by, self._box)
            except VaultUnavailableError as error:
                self._without_an_answer(error)
            except SecurityError as error:
                self._no_answer = None
                self._shut(
                    f"{error.detail} So the data of this server is locked.", error, "taken_back"
                )
            except Exception as error:  # a mistake here is no yes either (NFR-7)
                _log.exception("The app could not ask the key service.")
                self._without_an_answer(
                    VaultUnavailableError(f"The app could not ask it ({type(error).__name__}).")
                )
            else:
                self._yes, self._last_yes_at = self._clock(), self._asked_at
                self._no_answer = None
                if self._held.problem:
                    since = self._held.locked_at or self._asked_at
                    self._held.open(key)
                    self._opened(since)
        self._bring_work_in_line()
        return self.report()

    def report(self) -> KeyReport:
        with self._lock:
            problem = self._held.problem or self._no_answer
            left = GOES_ON - (self._clock() - self._yes)
            state = KeyState.NO_ANSWER if self._no_answer else KeyState.WORKS
            if self._held.problem:
                state = KeyState.LOCKED
            return KeyReport(
                state=state,
                name=self._by.name,
                last_yes_at=self._last_yes_at,
                asked_at=self._asked_at,
                locks_at=self._now() + timedelta(seconds=max(left, 0.0))
                if state is KeyState.NO_ANSWER
                else None,
                locked_at=self._held.locked_at,
                problem=problem.detail if problem else None,
                next_step=problem.next_step if problem else None,
                not_changed=self._not_changed,
            )

    def lock_again(self, given: Sequence[Master]) -> float:
        """Lock the key of the server with the first of these, or with the newest version of the same key.
        Nothing stops meanwhile. Returns the seconds that it took."""
        begin = self._clock()
        with self._lock:
            if not given:
                raise server_key.ServerKeyError("The secret of this server names no key service.")
            key = self._held.get()
            server_key.lock_with(
                self._sessions, self._audit, key, given[0], "security.server_key_locked_again"
            )
            self._by, self._not_changed = given[0], None
            self._box = server_key.saved_box(self._sessions)
        return self._clock() - begin

    # -- steps ---------------------------------------------------------------------------------------- #

    def _without_an_answer(self, error: SecurityError) -> None:
        first, self._no_answer = self._no_answer is None, error
        if self._held.problem:
            return
        if self._clock() - self._yes >= GOES_ON:
            minutes = round(GOES_ON / 60)
            self._shut(
                f"The key service has not answered for {minutes} minutes, so the data of this server is "
                "locked.",
                error,
                "no_answer",
            )
        elif first:
            self._note(
                "security.key_service_no_answer", AuditResult.FAILED,
                f"The key service does not answer. {error.detail} In {round(GOES_ON / 60)} minutes the "
                "server locks its data, unless the service answers again.",
                reason_code=error.code,
            )  # fmt: skip

    def _shut(self, says: str, error: SecurityError, why: str) -> None:
        if self._held.problem:
            return
        self._alerts.keep_address(True)
        self._held.lock(ServerKeyLockedError(says, next_step=error.next_step))
        self._forget()
        _log.warning("%s", says)
        self._note(
            "security.server_key_locked", AuditResult.SUCCEEDED,
            f"{says} Work stops until the key is there again.",
            why=why, reason_code=error.code,
            seconds_since_yes=round(self._clock() - self._yes),
        )  # fmt: skip

    def _opened(self, since: datetime) -> None:
        self._alerts.keep_address(False)
        self._note(
            "security.server_key_open_again", AuditResult.SUCCEEDED,
            "The key of the server is there again. Work goes on.",
            seconds_locked=round((self._now() - since).total_seconds()),
        )  # fmt: skip

    def _bring_work_in_line(self) -> None:
        """Outside the lock of the key, because stopping takes a while and nobody should wait for it."""
        with self._changes:
            if self._held.problem and not self._work_is_stopped:
                self._work.stop()
                self._work_is_stopped = True
            elif not self._held.problem and self._work_is_stopped:
                self._work.go_on()
                self._work_is_stopped = False

    def _note(self, action: str, result: AuditResult, says: str, **details: str | int) -> None:
        """The data is locked first, and the note comes after it. A database that is full must not
        keep the data open."""
        try:
            events.publish(TOPIC, {"locked": self._held.problem is not None})
            with self._sessions.session() as session:
                self._audit.record(
                    action, "server", "server", {"key": self._by.name, **details},
                    category=AuditCategory.SECURITY, result=result, actor=THE_APP, session=session,
                )  # fmt: skip
                self._alerts.add(session, action, "server", says)
        except Exception:
            _log.exception("Nobody could be told: %s", action)
        self._alerts.wake()
