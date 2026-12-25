"""How many calls a script may send. A script that is too fast waits, and the screens stay quick."""

from __future__ import annotations

import math
import time
from collections.abc import Callable

#: All three are proposed, see docs/decisions/E21.1.md.
CALLS_PER_SECOND = 50.0
CALLS_AT_ONCE = 200
"""So many may come in one go after a rest."""
MOST_OPEN = 16
"""Calls of one key that are answered at the same time."""


class Bucket:
    """Holds the calls that may still come. It fills up again with time."""

    def __init__(
        self,
        per_second: float = CALLS_PER_SECOND,
        most: int = CALLS_AT_ONCE,
        *,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        self._per_second = per_second
        self._most = most
        self._now = now
        self._left = float(most)
        self._seen = now()

    def take(self) -> int:
        """Take one call out. Returns 0, or the whole seconds until there is one again."""
        now = self._now()
        self._left = min(self._most, self._left + (now - self._seen) * self._per_second)
        self._seen = now
        if self._left >= 1:
            self._left -= 1
            return 0
        return max(1, math.ceil((1 - self._left) / self._per_second))
