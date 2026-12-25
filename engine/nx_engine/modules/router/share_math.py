"""Finds a rise in the share of requests that go to expensive models (RTR-17).

Everything here is counted in slots of ten minutes. A series is one key, one task, or all
requests. Its share now is compared with its own past, never with a fixed limit, because a
share that is high every day is no news.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import accumulate

SLOT_SECONDS = 600
#: How far back the past goes: 14 days.
HISTORY_SLOTS = 14 * 24 * 6

# All numbers below are proposed. docs/decisions/E19.13.md has a simulation with them.

#: A strong attack is found in the shortest window, a weak one in the longest. The slot that
#: goes on now counts as one, so these are the last 10 to 20 minutes, hour, and day.
WINDOWS = (2, 7, 145)
LONGEST = max(WINDOWS)
#: With fewer requests in a window, a share says little.
LEAST_IN_WINDOW = 30
#: With fewer requests in the past, nobody knows what is usual.
LEAST_BEFORE = 200
#: The share has to be higher by so much. 0.1 is ten points of a hundred.
LEAST_RISE = 0.10
#: How sure to be that the share in a window is no accident, in standard deviations.
SURE = 3.5
#: The windows of the past that differ most say nothing about the usual ups and downs.
STRANGEST = 0.1
#: The mean of a squared normal number, when the highest tenth is left out.
_MEAN_OF_THE_REST = 0.623
#: One key or task has this part of a rise. Then the alert is about it, and not about all.
MOST_OF_A_RISE = 0.8


@dataclass(frozen=True, slots=True)
class Counted:
    requests: int = 0
    expensive: int = 0

    def __add__(self, other: Counted) -> Counted:
        return Counted(self.requests + other.requests, self.expensive + other.expensive)

    def __sub__(self, other: Counted) -> Counted:
        return Counted(self.requests - other.requests, self.expensive - other.expensive)

    @property
    def share(self) -> float:
        return self.expensive / self.requests if self.requests else 0.0


@dataclass(frozen=True, slots=True, kw_only=True)
class Rise:
    slots: int
    """The length of the window in which it was found."""
    now: Counted
    before: Counted


def slot_of(at: datetime) -> int:
    return int(at.timestamp()) // SLOT_SECONDS


def time_of(slot: int) -> datetime:
    """The start of the slot."""
    return datetime.fromtimestamp(slot * SLOT_SECONDS, UTC)


def total(parts: Sequence[Counted]) -> Counted:
    return Counted(sum(p.requests for p in parts), sum(p.expensive for p in parts))


def lower_bound(counted: Counted, clumps: float = 1.0) -> float:
    """The lower end of the interval of Wilson for a share. So high it is at least, whatever
    chance did. ``clumps``: so many requests say as much as one that comes alone."""
    n = counted.requests / clumps
    if n == 0:
        return 0.0
    share, z2 = counted.share, SURE * SURE
    spread = SURE * math.sqrt(share * (1 - share) / n + z2 / (4 * n * n))
    return max(0.0, (share + z2 / (2 * n) - spread) / (1 + z2 / n))


def rises(last: Sequence[Counted], before: Counted, *, allowed: float = 0.0) -> list[Rise]:
    """The windows whose share is above the usual one of this series, the shortest first.

    ``last``: the slots of the longest window, the newest at the end. ``before``: everything
    earlier. ``allowed``: a share up to which a person called a rise expected."""
    everything, found = before + total(last), []
    for slots in WINDOWS:
        now = total(last[-slots:])
        past = everything - now
        if now.requests < LEAST_IN_WINDOW or past.requests < LEAST_BEFORE:
            continue
        if lower_bound(now) > max(past.share + LEAST_RISE, allowed):
            found.append(Rise(slots=slots, now=now, before=past))
    return found


def is_news(rise: Rise, past: Sequence[Counted], *, allowed: float = 0.0) -> bool:
    """A closer look at a window that ``rises`` found. ``past`` holds each slot up to it.

    Requests come in clumps: a hard conversation stays with the expensive model, and some
    hours are harder than others. How much that is, the past of this series says. And a window
    of the past with the same share means that this comes now and then, such as each night."""
    lower = lower_bound(rise.now, clumps_in(past, rise.slots))
    if lower <= max(rise.before.share + LEAST_RISE, allowed):
        return False
    return not any(
        w.requests >= LEAST_IN_WINDOW and w.share >= lower for w in _windows(past, rise.slots, 1)
    )


def _windows(past: Sequence[Counted], slots: int, step: int) -> Iterator[Counted]:
    requests = [0, *accumulate(p.requests for p in past)]
    expensive = [0, *accumulate(p.expensive for p in past)]
    for end in range(len(past), slots - 1, -step):
        begin = end - slots
        yield Counted(requests[end] - requests[begin], expensive[end] - expensive[begin])


def clumps_in(past: Sequence[Counted], slots: int) -> float:
    """How much more the share went up and down than that of requests that come alone. It is 1
    for those."""
    usual = total(past).share
    spread = usual * (1 - usual)
    if spread == 0:
        return 1.0
    apart = sorted(
        (w.expensive - usual * w.requests) ** 2 / (w.requests * spread)
        for w in _windows(past, slots, slots)
        if w.requests
    )
    rest = apart[: math.ceil(len(apart) * (1 - STRANGEST))]
    return max(1.0, sum(rest) / len(rest) / _MEAN_OF_THE_REST) if rest else 1.0


def began(last: Sequence[Counted], usual: float) -> int:
    """How many slots ago the rise began: the slot from which on the most requests are above
    the usual share. 0 is the slot that goes on now."""
    limit = usual + LEAST_RISE / 2
    best, best_ago, above = 0.0, 0, 0.0
    for ago, slot in enumerate(reversed(last)):
        above += slot.expensive - limit * slot.requests
        if above > best:
            best, best_ago = above, ago
    return best_ago


def carries[K](rise: Rise, parts: Mapping[K, Counted]) -> K | None:
    """The one part, such as a key, that makes the most of a rise. None: it is spread out."""
    usual = rise.before.share
    whole = rise.now.expensive - usual * rise.now.requests
    for name, part in parts.items():
        if part.expensive - usual * part.requests >= MOST_OF_A_RISE * whole > 0:
            return name
    return None


def most_in_an_hour(past: Sequence[Counted]) -> int:
    """The most expensive requests in one hour of the past, to suggest a limit for a key."""
    expensive = [0, *accumulate(p.expensive for p in past)]
    return max((b - a for a, b in zip(expensive, expensive[6:], strict=False)), default=0)
