"""Sort rows by what the base model can already say, and work out the shares.

The groups follow Gekhman and others (2024), https://aclanthology.org/2024.emnlp-main.444.pdf. Their
two middle groups are one here, and the task's own graders decide what is right.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from enum import StrEnum

from pydantic import Field

from nx_engine.core.types import ContractModel

#: Above this share of unknown rows the app warns (proposed in #67).
WARN_ABOVE = 50.0
#: A sample with fewer results says nothing about the other rows (proposed).
FEWEST_RESULTS = 30
_Z = 1.959964  # 95%


class FitProbeAnswer(StrEnum):
    """What came out of one answer of the model."""

    RIGHT = "right"
    WRONG = "wrong"
    REFUSED = "refused"
    UNDECIDED = "undecided"
    """No answer came, or the graders could not decide."""


class FitFactGroup(StrEnum):
    KNOWN = "known"
    PARTLY = "partly"
    UNKNOWN = "unknown"
    REFUSED = "refused"
    UNCHECKED = "unchecked"


#: Only these say something about knowledge. The shares count nothing else.
WITH_RESULT = (FitFactGroup.KNOWN, FitFactGroup.PARTLY, FitFactGroup.UNKNOWN)


def group_of(answers: Sequence[FitProbeAnswer]) -> FitFactGroup:
    """The group of a row. One right answer shows that the model knows something about it."""
    counts = {kind: answers.count(kind) for kind in FitProbeAnswer}
    right, refused = counts[FitProbeAnswer.RIGHT], counts[FitProbeAnswer.REFUSED]
    decided = len(answers) - counts[FitProbeAnswer.UNDECIDED]
    if decided * 2 <= len(answers):
        return FitFactGroup.UNCHECKED
    if right == decided:
        return FitFactGroup.KNOWN
    if right:
        return FitFactGroup.PARTLY
    return FitFactGroup.REFUSED if refused * 2 > decided else FitFactGroup.UNKNOWN


class FitFactShare(ContractModel):
    """One group. Without a share it does not count, and only its number is shown."""

    group: FitFactGroup
    rows: int
    percent: float | None = Field(description="Of the rows with a result, from 0 to 100.")
    low: float | None = Field(description="Of the 95% interval.")
    high: float | None


class FitFactFinding(StrEnum):
    TOO_FEW = "too_few"
    MOSTLY_NEW = "mostly_new"
    MOSTLY_KNOWN = "mostly_known"


class FitFactResult(ContractModel):
    shares: list[FitFactShare]
    results: int = Field(description="Rows that count: known, partly known and unknown.")
    asked_all: bool = Field(description="Every row was asked, so there is no sampling error.")
    finding: FitFactFinding
    sure: bool = Field(description="The whole interval lies on one side of the limit.")
    warn_above: float
    headline: str
    detail: str
    next_step: str

    def percent(self, group: FitFactGroup) -> float | None:
        return next(one.percent for one in self.shares if one.group is group)


def result_of(rows: Mapping[FitFactGroup, int], *, asked_all: bool) -> FitFactResult:
    """What the rows say about the dataset. ``asked_all`` means that no row is left to ask."""
    results = sum(rows.get(group, 0) for group in WITH_RESULT)
    shares = [_share(group, rows.get(group, 0), results, asked_all) for group in FitFactGroup]
    unknown = next(one for one in shares if one.group is FitFactGroup.UNKNOWN)
    if (
        unknown.percent is None
        or unknown.low is None
        or unknown.high is None
        or (results < FEWEST_RESULTS and not asked_all)
    ):
        finding, sure = FitFactFinding.TOO_FEW, False
    elif unknown.percent > WARN_ABOVE:
        finding, sure = FitFactFinding.MOSTLY_NEW, unknown.low > WARN_ABOVE
    else:
        finding, sure = FitFactFinding.MOSTLY_KNOWN, unknown.high <= WARN_ABOVE
    headline, detail, next_step = _words(finding, unknown, results, sure=sure, asked_all=asked_all)
    return FitFactResult(
        shares=shares,
        results=results,
        asked_all=asked_all,
        finding=finding,
        sure=sure,
        warn_above=WARN_ABOVE,
        headline=headline,
        detail=detail,
        next_step=next_step,
    )


def _share(group: FitFactGroup, rows: int, results: int, asked_all: bool) -> FitFactShare:
    if group not in WITH_RESULT or not results:
        return FitFactShare(group=group, rows=rows, percent=None, low=None, high=None)
    percent = rows / results * 100
    low, high = (percent, percent) if asked_all else interval(rows, results)
    return FitFactShare(
        group=group, rows=rows, percent=round(percent, 1), low=round(low, 1), high=round(high, 1)
    )


def interval(hits: int, total: int) -> tuple[float, float]:
    """The 95% interval after Wilson, in percent. It also holds for few rows and for 0 or all hits."""
    share, square = hits / total, _Z * _Z
    middle = share + square / (2 * total)
    spread = _Z * math.sqrt(share * (1 - share) / total + square / (4 * total * total))
    scale = 1 + square / total
    return max(0.0, (middle - spread) / scale) * 100, min(1.0, (middle + spread) / scale) * 100


def _words(
    finding: FitFactFinding, unknown: FitFactShare, results: int, *, sure: bool, asked_all: bool
) -> tuple[str, str, str]:
    if finding is FitFactFinding.TOO_FEW:
        return (
            "There are too few results to say something about the dataset",
            f"{results} rows gave a result. The app needs {FEWEST_RESULTS}.",
            "Ask more rows.",
        )
    of = f"The base model gave no right answer for {unknown.rows} of {results} rows"
    detail = f"{of} ({show(unknown.percent)})."
    if not asked_all:
        detail += (
            f" In the whole dataset it can be between {show(unknown.low)} and {show(unknown.high)}."
        )
    if finding is FitFactFinding.MOSTLY_KNOWN:
        doubt = "" if sure else f" So it can also be more than {show(WARN_ABOVE)}."
        return (
            "Most rows do not teach new facts",
            detail + doubt,
            ("" if sure else "Ask more rows to be sure. ")
            + "The facts in the unknown rows are still safer in documents.",
        )
    if not sure:
        detail += f" So it can also be less than {show(WARN_ABOVE)}."
    return (
        "Most rows teach facts that the base model does not know",
        f"{detail} Training on such rows made a model less accurate in a study.",
        "Keep these facts in documents, and test retrieval on “Cheaper options”.",
    )


def show(percent: float | None) -> str:
    return "not known" if percent is None else f"{percent:g}%"
