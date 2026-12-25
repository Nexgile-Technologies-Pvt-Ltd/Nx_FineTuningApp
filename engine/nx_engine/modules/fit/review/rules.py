"""Was an answer right? Written rules, without a clock, a storage or a language model.

A "yes" was right when the tuned model passes its test and saves money after all costs. A "no" was
right when what it recommended holds: the other option passes a later test, or the volume stayed below
break-even. Somebody who trains in spite of a "no" measures it as well.

What nobody measured cannot be judged. It is never counted as right.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import Field

from nx_engine.contracts.fit import Verdict
from nx_engine.core.types import BigInt, ContractModel, Money, UtcDatetime

from ..estimate import words


class FitReviewOutcome(StrEnum):
    RIGHT = "right"
    WRONG = "wrong"
    CANNOT_BE_JUDGED = "cannot_be_judged"


class FitReviewGroup(StrEnum):
    """These are never added up."""

    KEPT = "kept"  # nobody overruled the answer
    OVERRULED = "overruled"
    STOPPED_EARLY = "stopped_early"  # the line or its tuned model ended before the check date


class FitReviewBound(StrEnum):
    """How a measured saving compares with the real one."""

    EXACT = "exact"
    AT_MOST = "at_most"  # a cost is missing
    AT_LEAST = "at_least"  # a part of what the old model would have cost is missing
    UNSURE = "unsure"  # both


class FitReviewTest(ContractModel):
    """A test result that counts."""

    label: str
    passed: int
    cases: int
    passes: bool | None = Field(description="Empty when the rules could not be applied.")
    at: UtcDatetime | None


class FitReviewExpected(ContractModel):
    """What the answer rested on."""

    quality: str
    volume: BigInt | None = Field(description="Tokens a month.")
    break_even: BigInt | None = Field(description="Tokens a month. Empty when no volume pays.")
    has_break_even: bool = Field(description="False: nobody had worked it out.")
    saving: Money | None = Field(
        description="A month, with the one-time cost spread over the months of the estimate."
    )
    saving_note: str


class FitReviewMeasured(ContractModel):
    """What happened until the check date."""

    until: UtcDatetime
    tuned: FitReviewTest | None = Field(description="The newest test of the tuned model.")
    option: FitReviewTest | None = Field(
        description="The newest test of what the answer recommended, made after the answer."
    )
    volume: BigInt | None = Field(description="Tokens a month.")
    volume_note: str
    saving: Money | None = Field(description="A month, after all costs.")
    bound: FitReviewBound
    saving_months: list[str] = Field(description="Such as `2026-12`.")
    saving_note: str
    stopped: str | None = Field(description="Why the line counts as stopped early.")


class FitJudgement(ContractModel):
    outcome: FitReviewOutcome
    reason: str


_OPTIONS = {
    Verdict.IMPROVE_PROMPT: "a better prompt",
    Verdict.USE_RETRIEVAL: "the model with your documents",
    Verdict.USE_SMALLER_MODEL: "the smaller model",
}


def judge(
    answer: Verdict, expected: FitReviewExpected, measured: FitReviewMeasured
) -> FitJudgement:
    if not answer.is_no:
        worth_it, why = _tuning(measured)
        if worth_it is None:
            return _open(why)
        return _right(why) if worth_it else _wrong(why)
    if answer in _OPTIONS:
        return _option(_OPTIONS[answer], measured)
    worth_it, why = _tuning(measured)
    if worth_it is not None:
        return _wrong(f"{why} So tuning was worth it.") if worth_it else _right(why)
    if answer is Verdict.NO_PAYBACK:
        return _volume(expected, measured)
    return _open(
        "“Not yet” names what is missing. Only a tuned model could show that it was not needed. "
        + why
    )


def _tuning(measured: FitReviewMeasured) -> tuple[bool | None, str]:
    """Was tuning worth it? None when nobody can say, with the reason."""
    test, saving = measured.tuned, measured.saving
    if test is not None and test.passes is False:
        return False, f"The tuned model did not pass its test, with {_score(test)}."
    if saving is None:
        return None, measured.saving_note
    size = words.money(abs(saving.amount_micros), saving.currency)
    if saving.amount_micros <= 0:
        said = (
            f"The tuned model cost {size} a month more than the model before it"
            if saving.amount_micros
            else "The tuned model saved nothing"
        )
        if measured.bound in (FitReviewBound.EXACT, FitReviewBound.AT_MOST):
            return False, f"{said}, after all costs."
        return None, f"{said}, but a part of what the old model would have cost is not known."
    if measured.bound in (FitReviewBound.AT_MOST, FitReviewBound.UNSURE):
        return None, f"The tuned model saved at most {size} a month, and a cost is missing."
    if test is None or test.passes is None:
        return None, (
            f"The tuned model saved {size} a month, but no test says whether its answers are good "
            "enough."
        )
    return True, (
        f"The tuned model passed its test, with {_score(test)}, and saved {size} a month after all "
        "costs."
    )


def _option(name: str, measured: FitReviewMeasured) -> FitJudgement:
    test, nobody = measured.option, f"Nobody tested {name} after the answer."
    if test is not None:
        said = (
            f"{name[0].upper()}{name[1:]} was tested again after the answer, with {_score(test)}."
        )
        if test.passes is not None:
            return _right(f"{said} It passes.") if test.passes else _wrong(f"{said} It fails.")
        nobody = f"{said} That is not enough to say whether it passes."
    worth_it, why = _tuning(measured)
    if worth_it is False:
        return _right(f"{why} So not tuning was the better advice.")
    return _open(f"{why} {nobody}" if worth_it else nobody)


def _volume(expected: FitReviewExpected, measured: FitReviewMeasured) -> FitJudgement:
    if not expected.has_break_even:
        return _open("The answer had no break-even volume to compare with.")
    if expected.break_even is None:
        return _open(
            "At the prices of the answer no volume would have paid back, so a measured volume cannot "
            "show whether that was right."
        )
    if measured.volume is None:
        return _open(measured.volume_note)
    said = f"The task had {words.tokens(measured.volume)} tokens a month"
    limit = f"the break-even of {words.tokens(expected.break_even)}"
    if measured.volume < expected.break_even:
        return _right(f"{said}, which is below {limit}.")
    return _wrong(f"{said}, which is not below {limit}.")


def _score(test: FitReviewTest) -> str:
    return f"{test.passed:,} of {test.cases:,} cases right"


def _right(reason: str) -> FitJudgement:
    return FitJudgement(outcome=FitReviewOutcome.RIGHT, reason=reason)


def _wrong(reason: str) -> FitJudgement:
    return FitJudgement(outcome=FitReviewOutcome.WRONG, reason=reason)


def _open(reason: str) -> FitJudgement:
    return FitJudgement(outcome=FitReviewOutcome.CANNOT_BE_JUDGED, reason=reason)


def group_of(*, overruled: bool, stopped: bool) -> FitReviewGroup:
    """An answer that was overruled stays with those, also when the line was stopped."""
    if overruled:
        return FitReviewGroup.OVERRULED
    return FitReviewGroup.STOPPED_EARLY if stopped else FitReviewGroup.KEPT


def is_due(until: datetime, now: datetime) -> bool:
    return now >= until
