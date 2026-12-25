"""Whether the model in shadow answers better or worse than the real one, in numbers.

Both answered the same requests, and the same judge compared both with the same reference. So
only the requests with two different scores say something, and the pairs are what counts, not
two separate rates.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum

#: With fewer pairs nobody can say it (proposed).
LEAST_PAIRS = 30
_TWO_SIDED_95 = 1.96


class ShadowVerdict(StrEnum):
    TOO_FEW = "too_few"
    BETTER = "better"
    """The model in shadow is better, with 95% certainty."""
    WORSE = "worse"
    NOT_SURE = "not_sure"
    """The difference can be chance."""


@dataclass(frozen=True, slots=True, kw_only=True)
class PairedScores:
    both: int
    """Both answers are good."""
    only_real: int
    only_shadow: int
    neither: int

    @property
    def pairs(self) -> int:
        return self.both + self.only_real + self.only_shadow + self.neither

    @property
    def real_rate(self) -> float | None:
        return (self.both + self.only_real) / self.pairs if self.pairs else None

    @property
    def shadow_rate(self) -> float | None:
        return (self.both + self.only_shadow) / self.pairs if self.pairs else None

    @property
    def difference(self) -> tuple[float, float] | None:
        """With 95% certainty, the rate of the shadow minus the real one is between these. The
        interval of Agresti and Min (2005): half a pair is added to each of the four counts, so
        that it also holds when hardly any scores differ."""
        if self.pairs < LEAST_PAIRS:
            return None
        pairs = self.pairs + 2
        more, less = self.only_shadow + 0.5, self.only_real + 0.5
        middle = (more - less) / pairs
        error = math.sqrt(more + less - (more - less) ** 2 / pairs) / pairs
        return (
            max(-1.0, middle - _TWO_SIDED_95 * error),
            min(1.0, middle + _TWO_SIDED_95 * error),
        )

    @property
    def verdict(self) -> ShadowVerdict:
        if (between := self.difference) is None:
            return ShadowVerdict.TOO_FEW
        if between[0] > 0:
            return ShadowVerdict.BETTER
        return ShadowVerdict.WORSE if between[1] < 0 else ShadowVerdict.NOT_SURE
