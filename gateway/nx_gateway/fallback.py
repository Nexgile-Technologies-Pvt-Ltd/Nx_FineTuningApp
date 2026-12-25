"""What happens when a model gives no answer: try it again, take the next one, or stop.

A model that fails again and again is paused, so that requests do not wait for it. After
the pause one request tries it. When that works, the model is back, else it is paused
again, for longer.

Security checks do the opposite. They run before all of this, and a request that they do
not allow never gets here.
"""

from __future__ import annotations

import math
import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from enum import StrEnum
from typing import Any

from nx_gateway.settings import Fallback


class Step(StrEnum):
    AGAIN = "again"
    """The same model once more after a short wait, then the next one."""
    NEXT = "next"
    """The same model would fail again, or has had its time. Take the next one."""
    STOP = "stop"
    """No other model would do better, so the caller gets this error."""


class Sign(StrEnum):
    """What an error says about the model."""

    BROKEN = "broken"
    """Enough of these in a row pause the model."""
    WORKS = "works"
    """The model is there, and only this request does not fit."""
    NOTHING = "nothing"


@dataclass(frozen=True, slots=True, kw_only=True)
class ErrorRule:
    step: Step
    sign: Sign = Sign.BROKEN
    may_have_acted: bool = False
    """The model had the request, and could have worked on it before it failed."""


#: One rule for each error of a model. An error that is not here stops the request.
RULES: Mapping[str, ErrorRule] = {
    "router.model_unreachable": ErrorRule(step=Step.AGAIN),
    "router.model_busy": ErrorRule(step=Step.AGAIN),
    "router.model_failed": ErrorRule(step=Step.AGAIN, may_have_acted=True),
    "router.model_broke_off": ErrorRule(step=Step.AGAIN, may_have_acted=True),
    "router.model_too_slow": ErrorRule(step=Step.NEXT, may_have_acted=True),
    "router.model_stopped": ErrorRule(step=Step.NEXT, may_have_acted=True),
    "router.answer_not_readable": ErrorRule(step=Step.NEXT, may_have_acted=True),
    "router.model_key_refused": ErrorRule(step=Step.NEXT),
    "router.model_not_found": ErrorRule(step=Step.NEXT),
    "router.model_key_missing": ErrorRule(step=Step.NEXT, sign=Sign.NOTHING),
    "router.request_too_long": ErrorRule(step=Step.NEXT, sign=Sign.WORKS),
    "router.answer_too_large": ErrorRule(step=Step.STOP, sign=Sign.WORKS),
    "router.model_refused_request": ErrorRule(step=Step.STOP, sign=Sign.WORKS),
}

UNKNOWN_ERROR = ErrorRule(step=Step.STOP, sign=Sign.NOTHING)


def wait_before(
    repeat: int,
    settings: Fallback,
    asked_for: float | None = None,
    draw: Callable[[], float] = random.random,
) -> float | None:
    """Seconds to wait before this repeat, the first one being 1. None: do not wait for it.

    The wait doubles each time, and half of it is random, so that many requests that failed
    together do not come back together. When the model asks for a time, that time counts.
    """
    if asked_for is not None:
        return asked_for if asked_for <= settings.longest_wait_seconds else None
    wait = min(settings.first_wait_seconds * 2 ** (repeat - 1), settings.longest_wait_seconds)
    return wait * (0.5 + draw() / 2)


def asked_wait(retry_after: str | None, now: datetime | None = None) -> float | None:
    """The seconds in a ``retry-after`` header, which holds a number or a date."""
    if not retry_after:
        return None
    try:
        seconds = float(retry_after)
    except ValueError:
        try:
            at = parsedate_to_datetime(retry_after)
        except ValueError:
            return None
        at = at if at.tzinfo is not None else at.replace(tzinfo=UTC)
        seconds = (at - (now or datetime.now(UTC))).total_seconds()
    return max(0.0, seconds) if math.isfinite(seconds) else None


#: Tools of these types run at the agent, after it has got the answer. A model that is
#: asked twice only writes the call twice, and the agent sees one of them.
_AGENT_TOOLS = ("function", "custom")


def service_runs_tools(payload: Mapping[str, Any]) -> bool:
    """Whether the service of the model runs a tool by itself, such as a web search or a
    tool server. Then asking twice can run the tool twice."""
    if payload.get("web_search_options") is not None:
        return True
    tools = payload.get("tools")
    return isinstance(tools, list) and any(
        not isinstance(tool, dict) or tool.get("type") not in _AGENT_TOOLS for tool in tools
    )


# Pausing a model


class _Kind(StrEnum):
    NORMAL = "normal"
    TRIAL = "trial"
    """The one request that finds out if a paused model works again."""
    LAST_CHANCE = "last_chance"
    """The model is paused, but no other one is left."""


@dataclass(slots=True)
class _State:
    errors: int = 0
    """In a row."""
    pauses: int = 0
    """In a row, without a trial that worked."""
    until: float | None = None
    """The model is paused up to this time. None: it is not paused."""
    trial: Permit | None = None
    error_code: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class Pause:
    """A model that gets no requests now, except when no other one is left."""

    target_id: str
    error_code: str
    errors: int
    seconds: float
    """Until the next trial. Zero: the next request is the trial."""


class Breaker:
    """Knows which models are paused. All of it is in memory: after a new start of the
    gateway, each model gets a new chance."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._states: dict[str, _State] = {}
        self.settings = Fallback()

    def ask(self, target_id: str, *, last: bool) -> Permit | None:
        """None when the model is paused. The last model of a request is always asked."""
        state = self._states.setdefault(target_id, _State())
        kind = _Kind.NORMAL
        if state.until is not None:
            kind = _Kind.LAST_CHANCE
            if state.trial is None and self._clock() >= state.until:
                kind = _Kind.TRIAL
            elif not last:
                return None
        permit = Permit(self, target_id, kind)
        if kind is _Kind.TRIAL:
            state.trial = permit
        return permit

    def is_paused(self, target_id: str) -> bool:
        state = self._states.get(target_id)
        return state is not None and state.until is not None

    def paused(self) -> list[Pause]:
        return [
            Pause(
                target_id=target_id,
                error_code=state.error_code,
                errors=state.errors,
                seconds=max(0.0, state.until - self._clock()),
            )
            for target_id, state in self._states.items()
            if state.until is not None
        ]

    def forget(self, target_id: str) -> None:
        self._states.pop(target_id, None)

    def _worked(self, permit: Permit) -> None:
        state = self._states.get(permit.target_id)
        if state is None:
            return
        if state.until is None or permit.kind is not _Kind.NORMAL:
            # An answer to a request from before the pause does not end the pause.
            del self._states[permit.target_id]

    def _failed(self, permit: Permit, error_code: str) -> None:
        state = self._states.setdefault(permit.target_id, _State())
        if permit.kind is _Kind.TRIAL and state.trial is permit:
            state.trial = None
            state.errors += 1
        elif permit.kind is _Kind.NORMAL and state.until is None:
            state.errors += 1
            if state.errors < self.settings.errors_before_pause:
                return
        else:
            return
        state.pauses += 1
        state.error_code = error_code
        pause = self.settings.pause_seconds * state.pauses
        state.until = self._clock() + min(pause, self.settings.longest_pause_seconds)

    def _dropped(self, permit: Permit) -> None:
        state = self._states.get(permit.target_id)
        if state is not None and state.trial is permit:
            state.trial = None


class Permit:
    """The right to ask a model once or more for one request. Say what came of it."""

    __slots__ = ("_breaker", "kind", "target_id")

    def __init__(self, breaker: Breaker, target_id: str, kind: _Kind) -> None:
        self._breaker = breaker
        self.target_id = target_id
        self.kind = kind

    @property
    def once(self) -> bool:
        """The model is or was paused, so a repeat would only cost time."""
        return self.kind is not _Kind.NORMAL or self._breaker.is_paused(self.target_id)

    def worked(self) -> None:
        self._breaker._worked(self)

    def failed(self, error_code: str) -> None:
        sign = RULES.get(error_code, UNKNOWN_ERROR).sign
        if sign is Sign.BROKEN:
            self._breaker._failed(self, error_code)
        elif sign is Sign.WORKS:
            self._breaker._worked(self)
        else:
            self._breaker._dropped(self)

    def dropped(self) -> None:
        """Nobody knows if the model works, for example because the caller hung up."""
        self._breaker._dropped(self)
