"""How often the answers were right, for each version of the rules (FIT-15)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from fractions import Fraction

from pydantic import Field

from nx_engine.contracts.pricing import round_half_even
from nx_engine.core.types import ContractModel

from .rules import FitReviewGroup, FitReviewOutcome

LEAST_CASES = 10
"""With fewer, one case would move the percentage by more than 10 points."""


class FitReviewCounts(ContractModel):
    group: FitReviewGroup
    right: int
    wrong: int
    cannot_be_judged: int
    percent: int | None = Field(
        description="Right, of those that were right or wrong. Empty with fewer than 10 of them."
    )

    @property
    def judged(self) -> int:
        return self.right + self.wrong


class FitReviewRules(ContractModel):
    """The results of one version of the rules. Two versions are never added up."""

    rules_version: str
    is_current: bool
    waiting: int = Field(description="Answers whose check date has not come.")
    groups: list[FitReviewCounts]


def report(
    done: Iterable[tuple[str, FitReviewGroup, FitReviewOutcome]],
    waiting: Iterable[str],
    current: str,
) -> list[FitReviewRules]:
    """``done`` has the version of the rules, the group and the outcome of each case, and ``waiting``
    the version of the rules of each open one. The newest version comes first."""
    counts: dict[str, dict[FitReviewGroup, Counter[FitReviewOutcome]]] = {}
    for version, group, outcome in done:
        counts.setdefault(version, {}).setdefault(group, Counter())[outcome] += 1
    still_open = Counter(waiting)
    return [
        FitReviewRules(
            rules_version=version,
            is_current=version == current,
            waiting=still_open[version],
            groups=[
                _counts(group, counts[version][group])
                for group in FitReviewGroup
                if group in counts.get(version, {})
            ],
        )
        for version in sorted({*counts, *still_open}, key=_number, reverse=True)
    ]


def _counts(group: FitReviewGroup, found: Counter[FitReviewOutcome]) -> FitReviewCounts:
    right, wrong = found[FitReviewOutcome.RIGHT], found[FitReviewOutcome.WRONG]
    judged = right + wrong
    return FitReviewCounts(
        group=group,
        right=right,
        wrong=wrong,
        cannot_be_judged=found[FitReviewOutcome.CANNOT_BE_JUDGED],
        percent=round_half_even(Fraction(100 * right, judged)) if judged >= LEAST_CASES else None,
    )


def _number(version: str) -> tuple[int, str]:
    return (int(version) if version.isdigit() else 0, version)
