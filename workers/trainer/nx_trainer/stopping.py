"""Finds the best step, decides when to stop, and watches what a method can do wrong."""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import ClassVar


@dataclass(frozen=True, slots=True)
class Check:
    best: bool
    """This is the lowest validation loss so far."""
    without_improvement: int
    stop: bool


@dataclass(slots=True)
class BestTracker:
    """`patience` counts checks without an improvement of at least `min_change`.

    The best step is simply the one with the lowest loss, however small the difference is.
    """

    patience: int
    min_change: float
    enabled: bool
    best_loss: float = math.inf
    best_step: int | None = None
    reference: float = math.inf
    """The loss that the next one has to beat by `min_change`."""
    without_improvement: int = 0
    checks: int = 0
    first_step: int | None = None
    """The step of the first check."""

    @property
    def is_over(self) -> bool:
        return self.enabled and self.without_improvement >= self.patience

    def add(self, step: int, loss: float) -> Check:
        self.checks += 1
        if self.first_step is None:
            self.first_step = step
        best = math.isfinite(loss) and loss < self.best_loss
        if best:
            self.best_loss, self.best_step = loss, step
        if math.isfinite(loss) and loss < self.reference - self.min_change:
            self.reference = loss
            self.without_improvement = 0
        else:
            self.without_improvement += 1
        return Check(best, self.without_improvement, self.is_over)

    def forget_best(self) -> None:
        """Its checkpoint is gone, so the next check is the best one again."""
        self.best_loss, self.best_step = math.inf, None

    def begin_again(self) -> None:
        """For a fork: its settings are new, so it gets all of its patience."""
        self.reference = self.best_loss
        self.without_improvement = self.checks = 0
        self.first_step = None

    def state(self) -> dict[str, float | int | None]:
        """Goes into each checkpoint, so that patience goes on after a resume."""
        return {
            "best_loss": self.best_loss if math.isfinite(self.best_loss) else None,
            "best_step": self.best_step,
            "reference": self.reference if math.isfinite(self.reference) else None,
            "without_improvement": self.without_improvement,
            "checks": self.checks,
            "first_step": self.first_step,
        }

    def restore(self, state: dict[str, float | int | None]) -> None:
        best, reference, step = state["best_loss"], state["reference"], state["best_step"]
        self.best_loss = math.inf if best is None else float(best)
        self.reference = math.inf if reference is None else float(reference)
        self.best_step = None if step is None else int(step)
        self.without_improvement = int(state["without_improvement"] or 0)
        self.checks = int(state["checks"] or 0)
        first = state.get("first_step")
        self.first_step = None if first is None else int(first)


@dataclass(slots=True)
class RewardWatch:
    """Notices when the rewards of both answers fall together.

    A reward is `beta` times how much more likely the model finds an answer than before the
    training, as a logarithm. The margin can rise while the model finds both answers less and
    less likely. A little of that is normal, so all of this must be true (proposed):

    - the average over a window fell three times in a row, for both answers
    - the better answers are less than half as likely as before the training
    """

    window: int
    beta: float
    _chosen: list[float] = field(default_factory=list)
    _rejected: list[float] = field(default_factory=list)
    _means: list[tuple[float, float]] = field(default_factory=list)
    _told: bool = False

    FALLS: ClassVar[int] = 3

    def add(self, chosen: float | None, rejected: float | None) -> bool:
        """True once, at the step where it becomes clear."""
        if self._told or chosen is None or rejected is None:
            return False
        if not (math.isfinite(chosen) and math.isfinite(rejected)):
            return False
        self._chosen.append(chosen)
        self._rejected.append(rejected)
        if len(self._chosen) < self.window:
            return False
        self._means.append((sum(self._chosen) / self.window, sum(self._rejected) / self.window))
        self._chosen.clear()
        self._rejected.clear()
        last = self._means[-self.FALLS - 1 :]
        fell = len(last) > self.FALLS and all(
            now[0] < before[0] and now[1] < before[1]
            for before, now in zip(last, last[1:], strict=False)
        )
        self._told = fell and last[-1][0] < -self.beta * math.log(2)
        return self._told


LOOP_TOKENS = 32
LOOP_TIMES = 4
"""An answer ends in a loop when its last 32 tokens, or half of a shorter limit, only say the same
again, and the piece that comes again is there at least 4 times (proposed)."""


def ends_in_a_loop(answer: Sequence[int], longest: int) -> bool:
    """Only for an answer that reached its limit of `longest` tokens. One that ended by itself is
    no loop, whatever it repeats."""
    needed = min(LOOP_TOKENS, max(LOOP_TIMES, longest // 2))
    for piece in range(1, len(answer) // LOOP_TIMES + 1):
        length = max(needed, piece * LOOP_TIMES)
        if length > len(answer):
            return False
        tail = answer[-length:]
        if all(tail[at] == tail[at - piece] for at in range(length - 1, piece - 1, -1)):
            return True
    return False


@dataclass(slots=True)
class LoopWatch:
    """Notices when the answers of the model turn into loops.

    On-policy distillation does not repair it. A teacher that reads the same words four times also
    expects them a fifth time, so the difference between both models is small there.
    """

    ANSWERS: ClassVar[int] = 32
    SHARE: ClassVar[float] = 0.5
    """More than half of the last 32 answers (proposed)."""

    _last: deque[bool] = field(default_factory=lambda: deque(maxlen=LoopWatch.ANSWERS))

    def add(self, answers: Sequence[bool]) -> bool:
        self._last.extend(answers)
        return len(self._last) == self.ANSWERS and self.is_too_many(sum(self._last) / self.ANSWERS)

    @classmethod
    def is_too_many(cls, share: float | None) -> bool:
        return share is not None and share > cls.SHARE
