"""When a model gets one more server, and when it gives one back (SRV-6).

Three signs say that the servers will not keep up: questions of real users wait without a
break, the slowest first words come close to the limit of the line, or nearly all places are
taken. Loading takes minutes, so all three speak up before the limit is reached.

After each change nothing happens for a while. So a load that jumps up and down does not
start and stop servers all the time.

Nothing here starts anything. See `copies.py`.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from nx_engine.modules.serving.turns import Signals

MOST = 16
"""Servers for one model (proposed). No computer that we know has more GPUs."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Wish:
    """What a person has set for a model line."""

    least: int = 1
    most: int = 1
    limit_seconds: float | None = None
    """95 of 100 questions should have their first word after so long."""


def together(wishes: Iterable[Wish]) -> Wish | None:
    """For lines that share their servers. Each gets at least what it asks for."""
    found = list(wishes)
    if not found:
        return None
    limits = [wish.limit_seconds for wish in found if wish.limit_seconds is not None]
    return Wish(
        least=max(wish.least for wish in found),
        most=max(wish.most for wish in found),
        limit_seconds=min(limits, default=None),
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class Pace:
    """All of these are proposed."""

    window: float = 60.0
    """The first words of so many seconds count, and so does how full the servers were."""
    full: float = 0.8
    """So full on average is a sign. From here on, a little more load makes a queue."""
    waiting: float = 10.0
    """Somebody waited all this time. A few questions at the same moment are no reason yet."""
    early: float = 0.5
    """This part of the limit is the sign, because loading takes its time."""
    least_answers: int = 5
    """Fewer say nothing about a p95."""
    after_change: float = 60.0
    """The new server needs a moment before the figures show what it does."""
    quiet: float = 600.0
    """So long the others must have managed alone before one goes."""
    room: float = 0.5
    """And they must have been at most this full."""
    after_trouble: float = 600.0
    """When a copy could not start, or fell over."""


class Need(StrEnum):
    MORE = "more"
    FEWER = "fewer"
    NOTHING = "nothing"
    RESTING = "resting"
    """Too early to say after the last change."""


@dataclass(frozen=True, slots=True)
class Verdict:
    need: Need
    why: str = ""
    """A sentence for people, for the log of the line."""


class Judge:
    """Looks at one model again and again. Not for several threads."""

    def __init__(self, pace: Pace) -> None:
        self.pace = pace
        self._fill: deque[tuple[float, float]] = deque()
        """How full the servers were at each look."""
        self._waiting_since: float | None = None
        self._quiet_since: float | None = None
        self._not_before = -math.inf
        self._not_even_the_least_before = -math.inf

    def rest(self, now: float, seconds: float, *, for_all: bool = True) -> None:
        """Something has changed, so the next look counts only after a while. Without `for_all`,
        a model that has fewer servers than it should does not wait for the next one."""
        self._not_before = now + seconds
        if for_all:
            self._not_even_the_least_before = now + seconds
        self._waiting_since = self._quiet_since = None
        self._fill.clear()

    def look(self, now: float, signals: Signals, servers: int, wish: Wish) -> Verdict:
        """`servers` counts those that answer now."""
        slowest = p95(signals.first_words, self.pace.least_answers)
        limit = wish.limit_seconds
        is_slow = slowest is not None and limit is not None and slowest >= self.pace.early * limit
        self._waiting_since = _since(self._waiting_since, now, signals.waiting > 0)
        fill = self._average(now, signals.running / max(signals.slots, 1))
        room = (servers - 1) * signals.slots / max(servers, 1) * self.pace.room
        is_quiet = not signals.waiting and not is_slow and signals.running <= room
        self._quiet_since = _since(self._quiet_since, now, is_quiet)
        if servers < wish.least and now >= self._not_even_the_least_before:
            return Verdict(Need.MORE, f"This model should have at least {wish.least} servers.")
        if now < self._not_before:
            return Verdict(Need.RESTING)
        if servers > wish.most:
            return Verdict(Need.FEWER, "The largest number of servers was lowered.")
        if is_slow:
            assert slowest is not None and limit is not None
            return Verdict(
                Need.MORE,
                f"95 of 100 questions had their first word after {seconds_text(slowest)} or less. "
                f"The limit is {seconds_text(limit)}.",
            )
        if _lasted(self._waiting_since, now, self.pace.waiting):
            return Verdict(
                Need.MORE,
                f"Questions waited for a free place for {seconds_text(self.pace.waiting)} "
                "without a break.",
            )
        if fill is not None and fill >= self.pace.full:
            return Verdict(
                Need.MORE,
                f"{fill:.0%} of the places were taken in the last {seconds_text(self.pace.window)}. "
                "Soon, questions would have to wait.",
            )
        if servers > wish.least and _lasted(self._quiet_since, now, self.pace.quiet):
            minutes = f"{self.pace.quiet / 60:.0f} minutes"
            return Verdict(Need.FEWER, f"The other servers were enough for {minutes}.")
        return Verdict(Need.NOTHING)

    def _average(self, now: float, fill: float) -> float | None:
        """Over the window. None before it is over."""
        self._fill.append((now, fill))
        while now - self._fill[0][0] > self.pace.window:
            self._fill.popleft()
        if now - self._fill[0][0] < 0.9 * self.pace.window:
            return None
        return sum(share for _, share in self._fill) / len(self._fill)


def p95(seconds: Sequence[float], least: int = 1) -> float | None:
    """By nearest rank, as in `figures.percentiles`. None when there are too few."""
    if len(seconds) < least:
        return None
    return sorted(seconds)[math.ceil(0.95 * len(seconds)) - 1]


def seconds_text(seconds: float) -> str:
    if seconds == 1:
        return "1 second"
    return f"{seconds:.0f} seconds" if seconds >= 10 else f"{seconds:.1f} seconds"


def _since(before: float | None, now: float, is_so: bool) -> float | None:
    return (now if before is None else before) if is_so else None


def _lasted(since: float | None, now: float, seconds: float) -> bool:
    return since is not None and now - since >= seconds
