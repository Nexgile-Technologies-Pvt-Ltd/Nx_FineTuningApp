"""Holds the guardrails of all lines ready, and watches the requests to live models.

The small models that some rules ask run as long as a line that needs them is live. They start by
themselves, also again after an error, and end when nobody needs them any more.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from time import monotonic, perf_counter
from typing import Any, Protocol

from nx_engine.contracts.serving import (
    Endpoint,
    EndpointState,
    ModelRef,
    Purpose,
    ServingError,
    StartFailedError,
)
from nx_engine.modules.serving.guard.answers import AnswerCheck
from nx_engine.modules.serving.guard.asking import Ask, CheckFailedError
from nx_engine.modules.serving.guard.check import CHECK_FAILED, Guard, Notes, StoppedError
from nx_engine.modules.serving.guard.questions import check
from nx_engine.modules.serving.guard.rules import (
    GuardAction,
    GuardDirection,
    GuardMode,
    Guardrails,
    GuardRule,
    GuardRuleKind,
    WhenCheckFails,
    require_sound,
)
from nx_engine.modules.serving.guard.saved import KEPT, Saved, SavedGuardrails

log = logging.getLogger(__name__)

WRITE_EVERY = 1.0
LOOK_EVERY = timedelta(seconds=20)
"""How often it looks whether the small models still run (proposed)."""
LINGER = timedelta(seconds=60)
"""A small model ends only when nobody has needed it for so long. Between two versions of a line
there can be a moment without any (proposed)."""
CLEAN_EVERY = timedelta(hours=6)
MOST_LATER = 200
"""Texts that wait for a check that only logs. When more come, those are not checked, and the log
says so."""
AT_ONCE = 2
PATIENCE = 600.0
"""Seconds that a small model may take to load before a switch gives up (proposed)."""
_REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


class Servers(Protocol):
    def start(self, model_ref: ModelRef, purpose: Purpose) -> Endpoint: ...
    def end(self, endpoint_id: str, reason: str) -> Endpoint: ...
    def endpoints(self) -> Iterable[Endpoint]: ...


@dataclass(frozen=True, slots=True)
class ModelState:
    """How a small model does that a rule asks."""

    model_id: str
    state: EndpointState | None
    """None when it does not run, because no line that needs it is live."""
    step: str | None = None
    reason: str | None = None
    next_step: str | None = None


class Keeper:
    def __init__(
        self,
        saved: SavedGuardrails,
        ask: Ask,
        servers: Servers,
        clock: Callable[[], datetime],
        *,
        write_every: float = WRITE_EVERY,
        look_every: timedelta = LOOK_EVERY,
        linger: timedelta = LINGER,
        elsewhere: Callable[[], Iterable[str]] = tuple,
    ) -> None:
        """`elsewhere` are the lines whose version answers at another place."""
        self.saved = saved
        self._ask = ask
        self._servers = servers
        self._clock = clock
        self._write_every = write_every
        self._look_every = look_every
        self._linger = linger
        self._elsewhere = elsewhere
        self._idle_since: dict[str, datetime] = {}
        """The small models that nobody needs now."""
        self._settings: dict[str, Saved] = {}
        self._guards: dict[str, Guard | None] = {}
        """Only lines with an active rule. None when the settings cannot be used."""
        self._problems: dict[str, ServingError] = {}
        self._one_look = threading.Lock()
        self._ending = threading.Event()
        self._soon = threading.Event()
        self._thread: threading.Thread | None = None
        self._later: set[asyncio.Task[None]] = set()
        self._turns: asyncio.Semaphore | None = None

    def open(self) -> None:
        for line_id, saved in self.saved.all().items():
            if saved is None:
                self._guards[line_id] = None
            else:
                self._use(line_id, saved)
        self._thread = threading.Thread(target=self._work, name="serving-guardrails", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._ending.set()
        self._soon.set()
        if self._thread:
            self._thread.join(10)
        self.saved.write()

    def _work(self) -> None:
        looked = cleaned = None
        while not self._ending.is_set():
            called = self._soon.wait(self._write_every)
            self._soon.clear()
            now = self._clock()
            try:
                self.saved.write()
                if called or looked is None or now - looked >= self._look_every:
                    self.look_after_models()
                    looked = now
                if cleaned is None or now - cleaned >= CLEAN_EVERY:
                    self.saved.forget_before(now - KEPT)
                    cleaned = now
            except Exception:
                log.exception("The care for the guardrails had a problem. Trying again.")

    # --- the settings ---

    def get(self, line_id: str) -> Saved:
        return self._settings.get(line_id, Saved(Guardrails()))

    def save(self, line_id: str, settings: Guardrails, revision: int) -> Saved:
        """They count from the next request on. Raises RuleError when a rule cannot work."""
        require_sound(settings)
        saved = self.saved.save(line_id, settings, revision)
        self._use(line_id, saved)
        self.look_soon()
        return saved

    def _use(self, line_id: str, saved: Saved) -> None:
        guard = None
        if saved.settings.is_active:
            try:
                guard = Guard(saved.settings, line_id=line_id)
            except Exception as error:
                log.error("The guardrails of a line cannot be used: %s", type(error).__name__)
        self._settings[line_id] = saved
        if saved.settings.is_active:
            self._guards[line_id] = guard
        else:
            self._guards.pop(line_id, None)

    # --- one request ---

    def watch(self, line_id: str, version_id: str, request_id: str | None) -> Watch | None:
        """None when no rule is active for this line."""
        if line_id not in self._guards:
            return None
        if request_id and not _REQUEST_ID.fullmatch(request_id):
            request_id = None
        return Watch(self, self._guards[line_id], line_id, version_id, request_id)

    def ask_later(
        self, watch: Watch, guard: Guard, rule: GuardRule, said: GuardDirection, text: str
    ) -> None:
        """Runs on the loop of the door."""
        notes = Notes(guard.is_test)

        async def work() -> None:
            try:
                async with self._turns or asyncio.Semaphore(AT_ONCE):
                    if await self._ask(rule, guard.line_id, text):
                        notes.add(rule, said)
            except CheckFailedError:
                guard.note_failed(rule, notes, said)
            if notes.each:
                watch.note(notes)

        if self._turns is None:
            self._turns = asyncio.Semaphore(AT_ONCE)
        if len(self._later) >= MOST_LATER:
            guard.note_failed(rule, notes, said)
            watch.note(notes)
            return
        task = asyncio.create_task(work())
        self._later.add(task)
        task.add_done_callback(self._later.discard)

    @property
    def ask(self) -> Ask:
        return self._ask

    # --- the small models ---

    def look_soon(self) -> None:
        self._soon.set()

    def server_of(self, model_id: str) -> str | None:
        """The model server that is ready to check, or None."""
        for endpoint in self._running():
            if endpoint.model.base_model_id == model_id and endpoint.state is EndpointState.READY:
                return endpoint.id
        return None

    def lines_of(self, model_id: str) -> list[str]:
        """The live lines whose guardrails ask this small model."""
        live = self._live_lines()
        return sorted(
            line_id
            for line_id, saved in list(self._settings.items())
            if line_id in live and model_id in saved.settings.small_models
        )

    def look_after_models(self) -> None:
        """Start what a live line needs, and end what no line needs any more."""
        with self._one_look:
            needed = self._needed()
            running = {it.model.base_model_id: it for it in self._running()}
            now = self._clock()
            for model_id, endpoint in running.items():
                if model_id in needed:
                    self._idle_since.pop(endpoint.id, None)
                elif now - self._idle_since.setdefault(endpoint.id, now) >= self._linger:
                    del self._idle_since[endpoint.id]
                    self._servers.end(endpoint.id, "No live version needs it any more.")
            for model_id in sorted(needed):
                there = running.get(model_id)
                if there and there.state in (EndpointState.STARTING, EndpointState.READY):
                    self._problems.pop(model_id, None)
                    continue
                try:
                    self._servers.start(ModelRef.base(model_id), Purpose.GUARDRAIL)
                    self._problems.pop(model_id, None)
                except ServingError as error:
                    self._problems[model_id] = error
                    log.warning("A small model of the guardrails does not start: %s", error.code)

    def wait_until_ready(self, line_id: str, patience: float = PATIENCE) -> None:
        """Before real users come: without its small models, a line that is closed when a check
        fails would answer nobody. Raises StartFailedError then."""
        settings = self.get(line_id).settings
        if settings.mode is not GuardMode.ON or settings.when_check_fails is WhenCheckFails.OPEN:
            return
        stopping = {
            rule.model_id
            for rule in settings.rules
            if rule.enabled
            and rule.kind is GuardRuleKind.MODEL
            and rule.action is GuardAction.BLOCK
        }
        until = monotonic() + patience
        self.look_after_models()
        while waiting := [
            it
            for it in self.models(line_id)
            if it.model_id in stopping and it.state is not EndpointState.READY
        ]:
            for state in waiting:
                if state.state is EndpointState.FAILED:
                    raise StartFailedError(
                        f"The guardrails need the small model {state.model_id}, and it does not "
                        f"run. {state.reason or ''}".strip(),
                        next_step=state.next_step or "Look at the guardrails of this model line.",
                    )
            if monotonic() > until or self._ending.wait(0.2):
                raise StartFailedError(
                    "The small model of the guardrails is still loading.",
                    next_step="Wait until it has loaded, then switch again.",
                )

    def models(self, line_id: str) -> list[ModelState]:
        running = {it.model.base_model_id: it for it in self._running()}
        found = []
        for model_id in sorted(self.get(line_id).settings.small_models):
            endpoint, problem = running.get(model_id), self._problems.get(model_id)
            if endpoint is not None:
                state = ModelState(
                    model_id,
                    endpoint.state,
                    endpoint.step,
                    endpoint.reason,
                    endpoint.next_step,
                )
            elif problem is not None:
                state = ModelState(
                    model_id, EndpointState.FAILED, None, problem.detail, problem.next_step
                )
            else:
                state = ModelState(model_id, None)
            found.append(state)
        return found

    def _running(self) -> list[Endpoint]:
        return [it for it in self._servers.endpoints() if it.purpose is Purpose.GUARDRAIL]

    def _live_lines(self) -> set[str | None]:
        """Also those whose version only answers at another place. Its questions pass here too."""
        here = {it.line_id for it in self._servers.endpoints() if it.purpose is Purpose.PRODUCTION}
        return here | set(self._elsewhere())

    def _needed(self) -> set[str]:
        live = self._live_lines()
        return {
            model_id
            for line_id, saved in list(self._settings.items())
            if line_id in live
            for model_id in saved.settings.small_models
        }


class Watch:
    """The checks of one request."""

    def __init__(
        self,
        keeper: Keeper,
        guard: Guard | None,
        line_id: str,
        version_id: str,
        request_id: str | None,
    ) -> None:
        self._keeper = keeper
        self._guard = guard
        self._line_id = line_id
        self._version_id = version_id
        self._request_id = request_id
        self._notes = Notes(guard.is_test if guard else False)
        self._question_ms = 0.0
        self._answer: AnswerCheck | None = None

    async def question(self, body: dict[str, Any]) -> None:
        """Changes `body` where a rule removes something. Raises StoppedError."""
        if self._guard is None:
            raise StoppedError(CHECK_FAILED, failed=True)
        started = perf_counter()
        await check(self._guard, self._notes, self._keeper.ask, body, self._ask_later)
        self._question_ms = (perf_counter() - started) * 1000

    async def whole(self, data: bytes) -> bytes:
        return await self._check().whole(data)

    def stream(self, pieces: AsyncIterator[bytes]) -> AsyncGenerator[bytes]:
        return self._check().stream(pieces)

    def _check(self) -> AnswerCheck:
        assert self._guard is not None
        self._answer = AnswerCheck(self._guard, self._notes, self._keeper.ask, self._ask_later)
        return self._answer

    def _ask_later(self, rule: GuardRule, said: GuardDirection, text: str) -> None:
        assert self._guard is not None
        self._keeper.ask_later(self, self._guard, rule, said, text)

    def end(self) -> None:
        """The request has ended, in whatever way."""
        added = self._answer.added if self._answer else None
        first = added.first_ms if added else None
        total = added.total_ms if added else None
        if self._notes.each or total is not None:
            self._keeper.saved.add(
                self._line_id,
                self._version_id,
                self._request_id,
                tuple(self._notes.each.values()),
                first_ms=None if first is None else first + self._question_ms,
                total_ms=None if total is None else total + self._question_ms,
            )

    def note(self, notes: Notes) -> None:
        """What a check has found that came later."""
        self._keeper.saved.add(
            self._line_id, self._version_id, self._request_id, tuple(notes.each.values())
        )
