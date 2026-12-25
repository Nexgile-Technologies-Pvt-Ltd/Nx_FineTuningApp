"""What the confidence value of a model says about its mistakes, in numbers.

``measure`` gets the confidence of each answer to a test question, and whether the answer was
right. The question behind it: can a limit for this value tell wrong answers from right ones?
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

#: With fewer wrong or right answers, nobody can say it (proposed).
LEAST_OF_EACH = 10
#: Below it, the value says little about mistakes (proposed). 0.5 is a coin toss.
LEAST_USEFUL = 0.65
#: The limits that the screen compares.
LIMITS = (0.5, 0.6, 0.7, 0.8, 0.9, 0.95)
_TWO_SIDED_95 = 1.96


class ConfidenceVerdict(StrEnum):
    USEFUL = "useful"
    MEANS_LITTLE = "means_little"
    TOO_FEW = "too_few"
    """Too few wrong or right answers to say it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class AtLimit:
    """What a rule with this limit would have done with the test questions."""

    limit: float
    caught: int
    """Wrong answers below the limit: these questions go to the stronger model."""
    needless: int
    """Right answers below the limit. They go there, too, and cost twice."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Measured:
    right: int
    wrong: int
    verdict: ConfidenceVerdict
    ranks_right: float | None
    """Take one wrong and one right answer: how often had the wrong one less confidence?
    0.5 is a coin toss. This is the area under the ROC curve. None without both kinds."""
    ranks_right_low: float | None
    """With 95% certainty it is not lower than this."""
    at_limits: tuple[AtLimit, ...]


def measure(answers: Iterable[tuple[float, bool]], *, limits: Sequence[float] = LIMITS) -> Measured:
    answers = list(answers)
    right = sorted(value for value, passed in answers if passed)
    wrong = sorted(value for value, passed in answers if not passed)
    area = _area(right, wrong)
    low = max(0.0, area - _TWO_SIDED_95 * _error(area, right, wrong)) if area is not None else None
    if area is None or low is None or min(len(right), len(wrong)) < LEAST_OF_EACH:
        verdict = ConfidenceVerdict.TOO_FEW
    elif area < LEAST_USEFUL or low <= 0.5:
        verdict = ConfidenceVerdict.MEANS_LITTLE
    else:
        verdict = ConfidenceVerdict.USEFUL
    return Measured(
        right=len(right),
        wrong=len(wrong),
        verdict=verdict,
        ranks_right=area,
        ranks_right_low=low,
        at_limits=tuple(
            AtLimit(
                limit=limit, caught=bisect_left(wrong, limit), needless=bisect_left(right, limit)
            )
            for limit in sorted(set(limits))
        ),
    )


def _area(right: Sequence[float], wrong: Sequence[float]) -> float | None:
    """Two answers with the same confidence count as half."""
    if not right or not wrong:
        return None
    halves = sum(2 * len(right) - bisect_left(right, w) - bisect_right(right, w) for w in wrong)
    return halves / (2 * len(right) * len(wrong))


def _error(area: float, right: Sequence[float], wrong: Sequence[float]) -> float:
    """The standard error by Hanley and McNeil (1982), see docs/decisions/E19.11.md."""
    two_wrong, two_right = area / (2 - area), 2 * area**2 / (1 + area)
    spread = (
        area * (1 - area)
        + (len(wrong) - 1) * (two_wrong - area**2)
        + (len(right) - 1) * (two_right - area**2)
    )
    return math.sqrt(max(0.0, spread) / (len(right) * len(wrong)))
