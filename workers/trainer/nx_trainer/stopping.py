"""Finds the best step, and decides when to stop."""

from __future__ import annotations

import math
from dataclasses import dataclass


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
