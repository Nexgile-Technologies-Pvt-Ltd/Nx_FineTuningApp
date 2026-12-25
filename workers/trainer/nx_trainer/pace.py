"""How long the rest of a run will take."""

from __future__ import annotations

from collections import deque

WARM_UP_STEPS = 3
"""The first steps are slower, because the software still prepares itself."""


class Pace:
    """Looks at the last 20 steps only, so that the time left changes when a computer gets hot
    and slows down."""

    def __init__(self, steps_done: int = 0) -> None:
        self._steps: deque[float] = deque(maxlen=20)
        self._checks: deque[float] = deque(maxlen=5)
        self._seen = 0
        self.steps_done = steps_done

    def step(self, seconds: float) -> None:
        self._seen += 1
        if self._seen > 1:
            self._steps.append(seconds)

    def check(self, seconds: float) -> None:
        """A validation check with its checkpoint."""
        self._checks.append(seconds)

    def left(self, steps: int, checks: int, later_steps: float = 0.0) -> float | None:
        """Seconds. `later_steps` are the steps of the next stages, measured in steps of this
        one."""
        if self._seen < WARM_UP_STEPS:
            return None
        step = sum(self._steps) / len(self._steps)
        check = sum(self._checks) / len(self._checks) if self._checks else 0.0
        return round(step * (steps + later_steps) + check * checks, 1)
