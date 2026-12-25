"""How much a key may ask for in one minute, and in an hour from the expensive models.

The minute slides: what counts is the last 60 seconds, not the minute on the clock. So
nobody gets twice the limit around the full minute.

A request is counted when it comes in, with the tokens that it may need. When it ends, the
real number replaces that. So the limit can only be passed by what the open requests need
beyond their estimates, however many come at once.
"""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable, Collection
from dataclasses import dataclass, field

from nx_gateway.decide import KEY_LIMIT
from nx_gateway.errors import GatewayError
from nx_gateway.settings import Key

WINDOW_SECONDS = 60.0
HOUR_SECONDS = 3600.0


@dataclass(slots=True)
class _Use:
    at: float
    amount: int
    gone: bool = False
    """It is more than a minute old, so it does not count any more."""


@dataclass(slots=True)
class _Window:
    """What was used in the last minute, or in the last hour."""

    uses: deque[_Use] = field(default_factory=deque)
    total: int = 0
    seconds: float = WINDOW_SECONDS

    def add(self, now: float, amount: int) -> _Use:
        use = _Use(now, amount)
        self.uses.append(use)
        self.total += amount
        return use

    def forget_old(self, now: float) -> None:
        while self.uses and self.uses[0].at + self.seconds <= now:
            old = self.uses.popleft()
            old.gone = True
            self.total -= old.amount

    def correct(self, use: _Use, amount: int, now: float) -> None:
        """The estimate was wrong. What was used beyond it counts from now on."""
        if amount > use.amount:
            self.add(now, amount - use.amount)
        elif not use.gone:
            self.total -= use.amount - amount
            use.amount = amount

    def wait_for(self, amount: int, limit: int, now: float) -> float:
        """The seconds until there is room for ``amount``. Zero: there is room now."""
        too_much = self.total + amount - limit
        for use in self.uses:
            if too_much <= 0:
                break
            too_much -= use.amount
            if too_much <= 0:
                return use.at + self.seconds - now
        return 0.0


@dataclass(slots=True)
class _Counts:
    requests: _Window = field(default_factory=_Window)
    tokens: _Window = field(default_factory=_Window)
    expensive: _Window = field(default_factory=lambda: _Window(seconds=HOUR_SECONDS))


@dataclass(frozen=True, slots=True)
class Admission:
    """One request that was let in."""

    _limits: RateLimits
    _tokens: tuple[_Window, _Use] | None = None

    def end(self, tokens: int) -> None:
        """``tokens`` is what the request really used."""
        if self._tokens is not None:
            window, use = self._tokens
            window.correct(use, tokens, self._limits.clock())


class RateLimits:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._counts: dict[str, _Counts] = {}

    def keep(self, keys: Collection[Key]) -> None:
        """Forget the counts of keys that are gone."""
        groups = {key.counts_with for key in keys}
        self._counts = {group: c for group, c in self._counts.items() if group in groups}

    def admit(self, key: Key, *, input_tokens: int, output_tokens: int) -> Admission:
        """Count this request, or raise the usual error 429 with the time to wait."""
        if key.requests_per_minute is None and key.tokens_per_minute is None:
            return Admission(self)
        now = self.clock()
        counts = self._counts.setdefault(key.counts_with, _Counts())
        counts.requests.forget_old(now)
        counts.tokens.forget_old(now)
        if (most := key.requests_per_minute) is not None:
            wait = counts.requests.wait_for(1, most, now)
            if wait > 0:
                raise _too_many("requests", most, wait)
        needed = input_tokens + output_tokens
        if (most := key.tokens_per_minute) is not None:
            if input_tokens > most:
                raise _never(most)
            # The longest answer that a caller allows is seldom needed. When it alone is
            # above the limit, the request waits until nothing else counts.
            needed = min(needed, most)
            wait = counts.tokens.wait_for(needed, most, now)
            if wait > 0:
                raise _too_many("tokens", most, wait)
        # Both are counted also when only one has a limit, because the other can get one.
        counts.requests.add(now, 1)
        return Admission(self, (counts.tokens, counts.tokens.add(now, needed)))

    def wait_for_expensive(self, key: Key) -> float:
        """The seconds until this key may ask an expensive model again. Zero: it may now."""
        counts = self._counts.get(key.counts_with)
        if key.expensive_per_hour is None or counts is None:
            return 0.0
        now = self.clock()
        counts.expensive.forget_old(now)
        return counts.expensive.wait_for(1, key.expensive_per_hour, now)

    def count_expensive(self, key: Key) -> None:
        """Every key is counted, because it can get a limit in the middle of an hour."""
        now = self.clock()
        window = self._counts.setdefault(key.counts_with, _Counts()).expensive
        window.forget_old(now)
        window.add(now, 1)


def _too_many(what: str, most: int, wait: float) -> GatewayError:
    seconds = max(1, math.ceil(wait))
    return GatewayError(
        429,
        f"router.too_many_{what}",
        f"This key may use {most:,} {what} a minute, and this request would be more.",
        f"Wait {seconds} {'second' if seconds == 1 else 'seconds'}, then send it again.",
        kind="rate_limit_error",
        # The second one is for the clients of OpenAI. They prefer it, because it is exact.
        headers={"retry-after": str(seconds), "retry-after-ms": str(math.ceil(wait * 1000))},
    )


def too_many_expensive(most: int, wait: float) -> GatewayError:
    seconds = max(1, math.ceil(wait))
    return GatewayError(
        429,
        KEY_LIMIT,
        f"This key may ask expensive models {most:,} times an hour, and no other model may "
        "answer this request.",
        f"Wait {seconds} seconds, or change the limit of the key on the router screen.",
        kind="rate_limit_error",
        headers={"retry-after": str(seconds), "retry-after-ms": str(math.ceil(wait * 1000))},
    )


def _never(most: int) -> GatewayError:
    return GatewayError(
        413,
        "router.request_above_token_limit",
        f"This request alone is longer than the {most:,} tokens that this key may use in a minute.",
        "Send less text, or raise the limit of the key on the router screen.",
    )
