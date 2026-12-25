"""How much of the gap between the untuned student and the teacher is closed, and how sure that is.

    gap closed = (student - untuned student) / (teacher - untuned student)

All three answered the same cases, so the two differences go up and down together. The interval
takes that into account: E. C. Fieller, "Some problems in interval estimation", Journal of the
Royal Statistical Society B 16 (1954), 175-185. It gives no interval when the gap itself can be
zero, and then the ratio means nothing either.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import NormalDist

from nx_engine.contracts.evaluation import Difference, PairedComparison

CONFIDENCE = 0.95
_Z = NormalDist().inv_cdf(1 - (1 - CONFIDENCE) / 2)

_EXTRA = 0.5
"""Added to each of the four counts of a pair before its spread is calculated: A. Agresti and
Y. Min, "Simple improved confidence intervals for comparing matched proportions", Statistics in
Medicine 24 (2005), 729-740. Without it, a test in which nothing varies would look certain."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Closed:
    """Shares: 0.8 is 80%. It can be below 0 and above 1."""

    share: float
    low: float
    high: float


@dataclass(frozen=True, slots=True)
class PairChange:
    """The mean difference of a pair, and the square of its standard error."""

    mean: float
    variance: float

    @classmethod
    def of(cls, pair: PairedComparison) -> PairChange:
        cases = pair.cases + 4 * _EXTRA
        up, down = (pair.fixed + _EXTRA) / cases, (pair.broken + _EXTRA) / cases
        mean = up - down
        return cls(mean, (up + down - mean * mean) / cases)

    @property
    def interval(self) -> tuple[float, float]:
        """The true difference lies between the two, with 95% confidence."""
        half = _Z * math.sqrt(self.variance)
        return max(-1.0, self.mean - half), min(1.0, self.mean + half)


def gap_closed(
    student: PairedComparison, teacher: PairedComparison, between: PairedComparison
) -> Closed | None:
    """`student` and `teacher` are the comparisons with the untuned student, and `between` is the
    student against the teacher. None when the gap is not clearly more than zero."""
    pairs = (student, teacher, between)
    if any(pair.cases == 0 or pair.change is None for pair in pairs):
        return None
    if teacher.difference is not Difference.BETTER or not teacher.change:
        return None
    assert student.change is not None
    gain, gap, rest = (PairChange.of(pair) for pair in pairs)
    # The spread of a difference of two values tells how much they go together.
    together = (gain.variance + gap.variance - rest.variance) / 2
    square = _Z**2
    a = gap.mean**2 - square * gap.variance
    if a <= 0:
        return None
    b = gain.mean * gap.mean - square * together
    c = gain.mean**2 - square * gain.variance
    half = math.sqrt(max(0.0, b * b - a * c))
    share = student.change / teacher.change
    # Cases without a result are left out of a pair, so the counts can differ by a few.
    return Closed(share=share, low=min(share, (b - half) / a), high=max(share, (b + half) / a))
