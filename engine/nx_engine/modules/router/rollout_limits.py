"""Limits for a new model while a task moves to it: quality, errors, time and cost (RTR-13).

Only arithmetic. ``rollout_watch`` finds the requests, and ``rollouts`` acts. A limit looks at
the newest requests of the present step, so that an old good hour never hides a bad one. It
acts only when it was over for the time that a person has chosen, so a short peak is no reason.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from nx_gateway.timing import percentile

from nx_engine.contracts.pricing import Money
from nx_engine.contracts.router import RolloutConflictError

#: More requests would only make a limit slower to act (proposed).
MAX_REQUESTS = 1_000
MAX_MINUTES = 24 * 60
MAX_MILLISECONDS = 3_600_000


class LimitKind(StrEnum):
    """In the order in which a person reads them."""

    QUALITY = "quality"
    """The share of the scored answers that are as good as those of the reference."""
    ERRORS = "errors"
    """The share of the requests that the new model did not answer."""
    TIME = "time"
    """95% of the answers are complete within so many milliseconds."""
    COST = "cost"
    """The mean cost of a request, with a stronger model that answered instead."""


class LimitAction(StrEnum):
    HOLD = "hold"
    STEP_BACK = "step_back"
    """To the share before. From the first step, this is the start."""
    TO_START = "to_start"
    """The old model gets all of the task."""

    @property
    def strength(self) -> int:
        return list(LimitAction).index(self)


class LimitState(StrEnum):
    TOO_FEW = "too_few"
    """Too few requests so far. It never leads to a step, in no direction."""
    KEPT = "kept"
    OVER = "over"
    """Over the limit, and not yet for the chosen time."""
    NOT_MEASURED = "not_measured"
    """There are enough requests, and most of them have no value."""


#: So long a value may take after its request. Then it counts as missing (proposed).
COMES_WITHIN = {
    # The gateway keeps the texts for ten minutes.
    LimitKind.QUALITY: timedelta(minutes=10),
    LimitKind.ERRORS: timedelta(0),
    LimitKind.TIME: timedelta(0),
    LimitKind.COST: timedelta(minutes=2),
}


@dataclass(frozen=True, slots=True, kw_only=True)
class RolloutLimit:
    kind: LimitKind
    threshold: float
    """A share from 0 to 1 for the quality and the errors, milliseconds for the time, and
    millionths of a micro-unit for the cost."""
    action: LimitAction
    min_requests: int
    """So many of the newest requests count, and with fewer nothing happens."""
    minutes: int
    """The value must be over the limit for so long."""
    currency: str | None = None
    sample_percent: int = 0
    """Only for the quality: the share of the answers that gets a score."""
    budget: Money | None = None
    """Only for the quality: what the scores may cost at most."""

    def is_over(self, value: float) -> bool:
        return value < self.threshold if self.kind is LimitKind.QUALITY else value > self.threshold


@dataclass(frozen=True, slots=True)
class Seen:
    """One request that should have a value for a limit."""

    at: datetime
    value: float | None
    """None: it has none so far."""
    comes_later: bool = True
    """False: a value that is not there will never come."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Reading:
    state: LimitState
    value: float | None
    """Of the newest requests. None before the first one."""
    measured: int
    """The requests in this value."""
    still_over_at: datetime | None = None
    """The newest request, when those of the last minutes were over the limit, too."""


def read(limit: RolloutLimit, seen: Sequence[Seen], now: datetime) -> Reading:
    """``seen`` has the newest one first."""
    known = [one for one in seen if one.value is not None][: limit.min_requests]
    value, enough = _value_of(limit.kind, known), len(known) == limit.min_requests
    over = value is not None and enough and limit.is_over(value)
    newest = [one for one in known if one.at > now - timedelta(minutes=limit.minutes)]
    lately = _value_of(limit.kind, newest) if limit.minutes else value
    still_over_at = known[0].at if over and lately is not None and limit.is_over(lately) else None
    if still_over_at is not None:
        state = LimitState.OVER
    elif _is_missing(limit, seen, now):
        state = LimitState.NOT_MEASURED
    elif not enough:
        state = LimitState.TOO_FEW
    else:
        state = LimitState.OVER if over else LimitState.KEPT
    return Reading(state=state, value=value, measured=len(known), still_over_at=still_over_at)


def _is_missing(limit: RolloutLimit, seen: Sequence[Seen], now: datetime) -> bool:
    """Most of the newest requests have no value, although it had the time to come."""
    late = now - COMES_WITHIN[limit.kind]
    due = [one for one in seen if one.value is not None or not one.comes_later or one.at <= late][
        : limit.min_requests
    ]
    without = sum(one.value is None for one in due)
    return len(due) == limit.min_requests and 2 * without > len(due)


def _value_of(kind: LimitKind, known: Iterable[Seen]) -> float | None:
    values = [one.value for one in known if one.value is not None]
    if not values:
        return None
    return percentile(sorted(values), 95) if kind is LimitKind.TIME else sum(values) / len(values)


# What a person chooses


def checked(limits: Sequence[RolloutLimit]) -> tuple[RolloutLimit, ...]:
    kinds = [limit.kind for limit in limits]
    if len(set(kinds)) < len(kinds):
        raise RolloutConflictError(
            "Each value can have one limit only.", next_step="Leave out the second one."
        )
    for limit in limits:
        if (problem := _problem(limit)) is not None:
            raise RolloutConflictError(problem, next_step="Correct this limit.")
    return tuple(sorted(limits, key=lambda limit: list(LimitKind).index(limit.kind)))


def _problem(limit: RolloutLimit) -> str | None:
    if not 1 <= limit.min_requests <= MAX_REQUESTS or not 0 <= limit.minutes <= MAX_MINUTES:
        return f"A limit needs 1 to {MAX_REQUESTS:,} requests and 0 to {MAX_MINUTES:,} minutes."
    match limit.kind:
        case LimitKind.QUALITY:
            if not 0 < limit.threshold <= 1:
                return "The limit for the quality is above 0% and at most 100%."
            if not 1 <= limit.sample_percent <= 100:
                return "For the quality, 1% to 100% of the answers get a score."
        case LimitKind.ERRORS:
            if not 0 <= limit.threshold < 1:
                return "The limit for the errors is from 0% to 99%."
        case LimitKind.TIME:
            if not 0 < limit.threshold <= MAX_MILLISECONDS:
                return "The limit for the time is above zero and at most one hour."
        case LimitKind.COST:
            if limit.threshold <= 0 or limit.currency is None:
                return "The limit for the cost is an amount above zero."
    return None


# In words


def in_words(limit: RolloutLimit, reading: Reading, name: str) -> str:
    """The value and the limit, for the activity log and for people."""
    count, value = f"{reading.measured:,}", reading.value or 0.0
    if reading.state is LimitState.NOT_MEASURED:
        what = {
            LimitKind.QUALITY: "how good the answers are",
            LimitKind.ERRORS: "how many errors there are",
            LimitKind.TIME: "how long the answers take",
            LimitKind.COST: "what the requests cost",
        }[limit.kind]
        return (
            f"Nobody knows {what}: most of the last {limit.min_requests:,} requests that should "
            "have this value have none."
        )
    match limit.kind:
        case LimitKind.QUALITY:
            return (
                f"Quality: {_share(value)} of the last {count} scored answers of “{name}” are as "
                f"good as those of the reference. The limit is {_share(limit.threshold)}."
            )
        case LimitKind.ERRORS:
            return (
                f"Errors: “{name}” gave no answer to {_share(value)} of its last {count} "
                f"requests. The limit is {_share(limit.threshold)}."
            )
        case LimitKind.TIME:
            return (
                f"Time: 95% of the last {count} answers of “{name}” were complete within "
                f"{value / 1000:,.2f} s. The limit is {limit.threshold / 1000:,.2f} s."
            )
        case LimitKind.COST:
            currency = limit.currency or "USD"
            return (
                f"Cost: each of the last {count} requests of “{name}” cost "
                f"{_cost(value, currency)}. The limit is {_cost(limit.threshold, currency)}."
            )


def _share(value: float) -> str:
    """Never rounded onto the limit: 5.04% is over a limit of 5%."""
    return f"{100 * value:.2f}".rstrip("0").rstrip(".") + "%"


def _cost(picos: float, currency: str) -> str:
    """With all six places, because one request can cost less than a cent."""
    return (
        f"{Money.from_picos(round(picos), currency).rounded().micros / 1_000_000:,.6f} {currency}"
    )
