"""How long work says where it is, and how it is told to stop."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


class CancelledError(Exception):
    """The user stopped it. What was finished and checked is kept."""


def _quiet(step: str, done: int, total: int) -> None:
    pass


@dataclass(frozen=True, slots=True)
class Work:
    report: Callable[[str, int, int], None] = _quiet
    """Called with the step in words, and bytes done of bytes in total."""
    is_cancelled: Callable[[], bool] = lambda: False

    def go_on(self) -> None:
        if self.is_cancelled():
            raise CancelledError


NO_REPORT = Work()
