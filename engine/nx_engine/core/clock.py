"""A clock for time limits, which stands still while the computer sleeps.

`time.monotonic()` never jumps when somebody sets the clock or when daylight saving starts. But on Windows it
counts the time asleep (https://peps.python.org/pep-0418/#time-monotonic), and a job would then look dead after a night.
"""

from __future__ import annotations

import threading
import time

LONGEST_STEP = 5.0
"""A longer gap between two looks at the clock means that the computer was asleep, or hopelessly busy."""


class AwakeClock:
    """Counts seconds while somebody calls `now()` at least every few seconds."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last = time.monotonic()
        self._awake = 0.0

    def now(self) -> float:
        """Return the seconds that the computer was awake since this clock was made."""
        with self._lock:
            current = time.monotonic()
            self._awake += min(max(current - self._last, 0.0), LONGEST_STEP)
            self._last = current
            return self._awake
