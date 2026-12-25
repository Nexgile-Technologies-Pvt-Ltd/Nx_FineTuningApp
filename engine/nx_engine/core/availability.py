"""How often agents got an answer from a team server, counted from their real requests (NFR-5, E02.5).

    availability = answered / (answered + failed)

- **answered** has every complete answer, also one from a fallback model.
- **failed** has every request that ended with an error of a model or of the server, and every answer that broke off.
- **Left out** are requests that a rule, a limit or a key refused, requests that the model did not accept as they were,
  callers who hung up, and tests.

A request that never reached the gateway is in no log, so nobody can count it here. For that, a tool outside has to
ask the server from time to time.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from .types import utc_now

TARGET = 0.999
"""Of a month, for the endpoints and the router (NFR-5, proposed)."""
FORMULA = "answered / (answered + failed)"


class Ended(StrEnum):
    """How a request ended, see above."""

    ANSWERED = "answered"
    FAILED = "failed"
    LEFT_OUT = "left_out"


@dataclass(frozen=True, slots=True)
class Count:
    """Requests that one model got, and that ended the same way."""

    target_id: str | None
    """None when no model was asked."""
    ended: Ended
    requests: int


type Source = Callable[[datetime, datetime], Iterable[Count]]


def _nobody(_since: datetime, _until: datetime) -> Iterable[Count]:
    return ()


_source: Source = _nobody


def use_source(source: Source) -> None:
    """Say who counts the requests, because the core knows no module."""
    global _source
    _source = source


@dataclass(frozen=True, slots=True)
class Availability:
    """The figure for the router, or for one model."""

    target_id: str | None
    """None for the router, which is all models together."""
    answered: int
    failed: int

    @property
    def share(self) -> float | None:
        """None when there was no request that counts. That is not the same as 0 or 1."""
        counted = self.answered + self.failed
        return self.answered / counted if counted else None


@dataclass(frozen=True, slots=True)
class Report:
    """One month, up to now."""

    since: datetime
    until: datetime
    router: Availability
    models: tuple[Availability, ...]
    """A request that another model answered in the end counts for that model."""
    left_out: int


def month(year: int, number: int) -> tuple[datetime, datetime]:
    """The start of a month and of the next one, in UTC."""
    following = (year + 1, 1) if number == 12 else (year, number + 1)
    return datetime(year, number, 1, tzinfo=UTC), datetime(*following, 1, tzinfo=UTC)


def report(since: datetime, until: datetime) -> Report:
    """Count the requests of this time."""
    models: Counter[tuple[str | None, Ended]] = Counter()
    for one in _source(since, until):
        models[one.target_id, one.ended] += one.requests

    def total(ended: Ended) -> int:
        return sum(requests for (_, how), requests in models.items() if how is ended)

    names = sorted({name for name, ended in models if name and ended is not Ended.LEFT_OUT})
    return Report(
        since,
        until,
        Availability(None, total(Ended.ANSWERED), total(Ended.FAILED)),
        tuple(
            Availability(name, models[name, Ended.ANSWERED], models[name, Ended.FAILED])
            for name in names
        ),
        total(Ended.LEFT_OUT),
    )


def this_month() -> Iterable[tuple[Mapping[str, str], float]]:
    """For Prometheus. A model without a request that counts has no figure."""
    now = utc_now()
    since, until = month(now.year, now.month)
    found = report(since, until)
    for one in (found.router, *found.models):
        if one.share is not None:
            yield {"model": one.target_id or ""}, one.share
