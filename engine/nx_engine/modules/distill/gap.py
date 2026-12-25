"""What the test of the teacher and the untuned student says: go on, or stop and why (DST-2).

Nothing here reads, stores or asks a model. The rules, in this order:

1. Too many cases ended in an error: the test says nothing.
2. The untuned student passes the rules of the model line: use it as it is.
3. The teacher does not reach the floor: refused, because the student learns from its answers.
4. The gap reaches the minimum and chance alone does not explain it: go on. Otherwise stop, and
   say whether the gap is too small or the test set.
5. The teacher is clearly worse in a category that the prompts have too: stop and ask.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from statistics import NormalDist

from nx_engine.contracts.distill import DistilTestOutcome, same_category
from nx_engine.contracts.evaluation import (
    Assessment,
    Difference,
    EvaluationRun,
    PairedComparison,
    Rule,
    Score,
    SliceResult,
)
from nx_engine.contracts.fit import FitAnswer

from .money import Answer

CONFIDENCE = 0.95
MOST_ERRORS = 0.05
"""With a larger share of errors on one side, the scores say nothing (proposed)."""

FLOOR = 0.80
"""The floor that every model line starts with. It counts only when `evaluation` cannot say which
floors hold for this line."""

ENOUGH_FOR_A_FLOOR = 30
"""With so many cases, a rate below the floor is a failure (proposed). With fewer, the interval
has to be below the floor too."""


class DistilScore(Answer):
    """How one of the two did. A case that ended in an error counts as not passed."""

    cases: int
    passed: int
    errors: int
    rate: float


class DistilGap(Answer):
    """The teacher's share minus the student's, in points."""

    points: float
    low: float
    high: float
    """With 95% confidence the true gap lies between the two."""


class CategoryFinding(StrEnum):
    BETTER = "better"
    """The teacher is clearly better here, and by enough."""
    NOT_BETTER = "not_better"
    """No clear gap, or one that is too small."""
    WORSE = "worse"
    TEACHER_FAILS = "teacher_fails"
    """The teacher itself is below the floor of this category."""
    TOO_FEW_CASES = "too_few_cases"


class DistilCategory(Answer):
    name: str
    teacher: DistilScore
    student: DistilScore
    gap: DistilGap
    finding: CategoryFinding
    prompts: int
    """How many prompts of this distillation have the same category."""
    teacher_name: str | None = None
    """Whose answers these are, when there are several teachers."""


class DistilTestResult(Answer):
    outcome: DistilTestOutcome
    verdict: FitAnswer | None
    """The answer in the words of the fit check, when the test leads to one."""
    headline: str
    detail: str
    """Both scores, the gap and the number of cases."""
    next_step: str
    teacher: DistilScore
    student: DistilScore
    gap: DistilGap
    paired: bool
    """The two were compared case by case. Otherwise the interval is wider than it has to be."""
    minimum_points: float
    more_cases: int | None
    """About so many more would show whether the gap is there. None when nobody can say."""
    categories: list[DistilCategory]
    """Where the teacher is ahead least comes last."""
    offer: list[str]
    """The categories of the prompts in which distillation makes sense, when not all do."""
    notes: list[str]


@dataclass(frozen=True, slots=True, kw_only=True)
class Side:
    name: str
    run: EvaluationRun
    assessment: Assessment | None = None
    """What the rules of the model line say. None when `evaluation` cannot say it."""
    count: int = 1
    """So many models. Several teachers count as one, each in its own categories."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Change:
    """One share of passed cases minus another one, from -1 to 1."""

    change: float
    low: float
    high: float
    better: bool
    """Chance alone does not explain that the teacher is ahead."""
    worse: bool

    @property
    def gap(self) -> DistilGap:
        return DistilGap(points=_round(self.change), low=_round(self.low), high=_round(self.high))


def decide(
    teacher: Side,
    student: Side,
    *,
    minimum_points: float,
    prompt_categories: Mapping[str, int],
    compared: PairedComparison | None = None,
    compared_slices: Mapping[str, PairedComparison] | None = None,
    teacher_of: Mapping[str, str] | None = None,
    notes: Sequence[str] = (),
) -> DistilTestResult:
    """`compared` is the teacher against the student, case by case, when somebody could do it.
    `teacher_of` names the teacher of each category when there are several."""
    minimum = minimum_points / 100
    high, low = score_of_run(teacher.run), score_of_run(student.run)
    difference = difference_of(compared) or unpaired(high, low)
    categories = [
        one.model_copy(update={"teacher_name": (teacher_of or {}).get(one.name)})
        for one in _categories(teacher, student, minimum, prompt_categories, compared_slices or {})
    ]
    offer = [
        one.name for one in categories if one.finding is CategoryFinding.BETTER and one.prompts
    ]
    worse = [one.name for one in categories if one.finding is CategoryFinding.WORSE and one.prompts]
    all_found = list(notes)
    failing = [one.name for one in categories if one.finding is CategoryFinding.TEACHER_FAILS]
    if failing:
        all_found.append(
            f"The teacher itself is below the floor in {_list(failing)}. Look at its answers "
            "there before you train on them."
        )

    if teacher_of:
        all_found += _about_each_teacher(categories)

    outcome = _outcome(teacher, student, high, low, difference, minimum)
    if outcome is DistilTestOutcome.PASSED and worse:
        outcome = DistilTestOutcome.SOME_CATEGORIES
    missing = _more_cases(high.cases, difference, minimum)
    detail = (
        f"{teacher.name} passed {in_words(high)}, and the untuned {student.name} passed {in_words(low)}. "
        f"The gap is {points(difference.change)}, and with 95% confidence it lies between "
        f"{number(difference.low)} and {points(difference.high)}. This run asks for at least "
        f"{points(minimum)}."
    )
    headline, next_step = _words(
        outcome, teacher, student, high, low, worse=worse, more_cases=missing
    )
    if offer and outcome in _CAN_BE_NARROWED:
        next_step += (
            f" You can also go on with {_list(offer)} only, where the teacher is clearly better."
        )
    elif outcome in _CAN_BE_NARROWED and any(
        one.finding is CategoryFinding.BETTER for one in categories
    ):
        names = [one.name for one in categories if one.finding is CategoryFinding.BETTER]
        next_step += (
            f" The teacher is clearly better in {_list(names)}, but no prompt of this run has "
            "that category. Add such prompts, and distil only them."
        )
    return DistilTestResult(
        outcome=outcome,
        verdict=FitAnswer.USE_SMALLER_MODEL
        if outcome is DistilTestOutcome.STUDENT_GOOD_ENOUGH
        else None,
        headline=headline,
        detail=detail,
        next_step=next_step,
        teacher=high,
        student=low,
        gap=difference.gap,
        paired=difference_of(compared) is not None,
        minimum_points=minimum_points,
        more_cases=missing if outcome is DistilTestOutcome.NOT_ENOUGH_CASES else None,
        categories=categories,
        offer=offer if outcome in _CAN_BE_NARROWED else [],
        notes=all_found,
    )


_CAN_BE_NARROWED = (
    DistilTestOutcome.GAP_TOO_SMALL,
    DistilTestOutcome.NOT_ENOUGH_CASES,
    DistilTestOutcome.SOME_CATEGORIES,
)


def _outcome(
    teacher: Side,
    student: Side,
    high: DistilScore,
    low: DistilScore,
    difference: Change,
    minimum: float,
) -> DistilTestOutcome:
    if any(one.errors > MOST_ERRORS * one.cases for one in (high, low)):
        return DistilTestOutcome.INCOMPLETE
    if _is_good_enough(student):
        return DistilTestOutcome.STUDENT_GOOD_ENOUGH
    if _is_below(high, _overall_floor(teacher)):
        return DistilTestOutcome.TEACHER_FAILS
    if difference.better and difference.change >= minimum:
        return DistilTestOutcome.PASSED
    # The test set can see the smallest gap that counts when its interval is not wider than that.
    is_sharp = (difference.high - difference.low) / 2 <= minimum
    if difference.high < minimum or (difference.change < minimum and is_sharp):
        return DistilTestOutcome.GAP_TOO_SMALL
    return DistilTestOutcome.NOT_ENOUGH_CASES


def _about_each_teacher(categories: Sequence[DistilCategory]) -> list[str]:
    """Together they can be better while one of them is not worth its price."""
    better: dict[str, bool] = {}
    for one in categories:
        if one.teacher_name is not None:
            found = one.finding is CategoryFinding.BETTER
            better[one.teacher_name] = better.get(one.teacher_name, False) or found
    return [
        f"This test does not show that {name} is better than the untuned student in any of its "
        "categories. Ask yourself whether it is worth its price there."
        for name, found in better.items()
        if not found
    ]


# --- the rules of the model line --------------------------------------------


def _floors(side: Side) -> dict[str, float]:
    """The floor of each category. A category that does not decide is left out."""
    if side.assessment is None:
        return {part.name: FLOOR for part in side.run.slices}
    return {
        rule.slice: rule.limit
        for rule in side.assessment.rules
        if rule.rule is Rule.SLICE_FLOOR and rule.slice is not None and rule.limit
    }


def _overall_floor(side: Side) -> float:
    """The floors of the categories, each with the weight of its cases."""
    floors = _floors(side)
    parts = [part for part in side.run.slices if part.name in floors]
    cases = sum(part.score.cases for part in parts)
    if cases == 0:
        return FLOOR
    return sum(floors[part.name] * part.score.cases for part in parts) / cases


def _is_good_enough(side: Side) -> bool:
    if side.assessment is not None:
        return side.assessment.passed
    # The same idea as the rules for a release: no critical case fails, and every category shows
    # with 95% confidence that it reaches the floor.
    return (
        side.run.critical_failures == 0
        and bool(side.run.slices)
        and all(_shows(part.score, FLOOR) for part in side.run.slices)
    )


def _shows(score: Score, floor: float) -> bool:
    return score.failure_limit is not None and 1 - score.failure_limit >= floor


def _is_below(score: DistilScore, floor: float) -> bool:
    _, highest = wilson_95(score)
    return score.rate < floor and (score.cases >= ENOUGH_FOR_A_FLOOR or highest < floor)


# --- categories --------------------------------------------------------------


def _categories(
    teacher: Side,
    student: Side,
    minimum: float,
    prompt_categories: Mapping[str, int],
    compared: Mapping[str, PairedComparison],
) -> list[DistilCategory]:
    others = {part.name: part for part in student.run.slices}
    pairs = [
        (part, others[part.name])
        for part in teacher.run.slices
        if part.name in others and part.score.cases and others[part.name].score.cases
    ]
    if len(pairs) < 2:  # One category is the whole test set again.
        return []
    floors = _floors(teacher)
    prompts: dict[str, int] = {}
    for name, count in prompt_categories.items():
        prompts[same_category(name)] = prompts.get(same_category(name), 0) + count
    found = []
    for mine, other in pairs:
        high, low = score_of(mine.score), score_of(other.score)
        difference = difference_of(compared.get(mine.name)) or unpaired(high, low, looks=len(pairs))
        found.append(
            DistilCategory(
                name=mine.name,
                teacher=high,
                student=low,
                gap=difference.gap,
                finding=_finding(mine, high, difference, minimum, floors.get(mine.name)),
                prompts=prompts.get(same_category(mine.name), 0),
            )
        )
    return sorted(found, key=lambda one: (-one.gap.points, one.name))


def _finding(
    part: SliceResult,
    score: DistilScore,
    difference: Change,
    minimum: float,
    floor: float | None,
) -> CategoryFinding:
    if difference.worse:
        return CategoryFinding.WORSE
    if floor is not None and _is_below(score, floor):
        return CategoryFinding.TEACHER_FAILS
    if difference.better and difference.change >= minimum:
        return CategoryFinding.BETTER
    if not part.enough_cases:
        return CategoryFinding.TOO_FEW_CASES
    return CategoryFinding.NOT_BETTER


# --- numbers --------------------------------------------------------------------


def score_of_run(run: EvaluationRun) -> DistilScore:
    if run.score is None or run.score.cases == 0:
        return DistilScore(cases=0, passed=0, errors=0, rate=0.0)
    return score_of(run.score)


def score_of(score: Score) -> DistilScore:
    return DistilScore(
        cases=score.cases,
        passed=score.passed,
        errors=score.errors,
        rate=score.passed / score.cases,
    )


def difference_of(compared: PairedComparison | None) -> Change | None:
    if compared is None or compared.change is None or compared.interval is None:
        return None
    return Change(
        change=compared.change,
        low=compared.interval.low,
        high=compared.interval.high,
        better=compared.difference is Difference.BETTER,
        worse=compared.difference is Difference.WORSE,
    )


def _z(looks: int) -> float:
    """With several categories one of them is ahead by chance soon, so each needs more proof."""
    return NormalDist().inv_cdf(1 - (1 - CONFIDENCE) / 2 / looks)


def wilson(passed: int, cases: int, z: float) -> tuple[float, float]:
    """The score interval of Wilson for one share."""
    if cases == 0:
        return 0.0, 1.0
    rate, square = passed / cases, z * z
    middle = (rate + square / 2 / cases) / (1 + square / cases)
    half = (
        z * math.sqrt(rate * (1 - rate) / cases + square / 4 / cases / cases) / (1 + square / cases)
    )
    return max(0.0, middle - half), min(1.0, middle + half)


def wilson_95(score: DistilScore) -> tuple[float, float]:
    """Where the true share lies with 95% confidence."""
    return wilson(score.passed, score.cases, _z(1))


def unpaired(teacher: DistilScore, student: DistilScore, *, looks: int = 1) -> Change:
    """The difference of two shares with its interval: method 10 of R. G. Newcombe, Statistics in
    Medicine 17 (1998), 873-890.

    It does not know which cases both passed, so it is wider than a comparison case by case. That
    is the safe side: it asks for more cases, and never says "clearly better" too early.
    """
    z = _z(looks)
    low_1, high_1 = wilson(teacher.passed, teacher.cases, z)
    low_2, high_2 = wilson(student.passed, student.cases, z)
    change = teacher.rate - student.rate
    low = change - math.hypot(teacher.rate - low_1, high_2 - student.rate)
    high = change + math.hypot(high_1 - teacher.rate, student.rate - low_2)
    return Change(
        change=change, low=max(-1.0, low), high=min(1.0, high), better=low > 0, worse=high < 0
    )


def _more_cases(cases: int, found: Change, minimum: float) -> int | None:
    """An interval gets half as wide with four times the cases."""
    if cases == 0:
        return None
    if found.change >= minimum and found.change > 0:
        half, wanted = found.change - found.low, found.change
    else:
        half, wanted = (found.high - found.low) / 2, minimum
    if wanted <= 0 or half <= wanted:
        return None
    return max(1, math.ceil(cases * (half / wanted) ** 2) - cases)


# --- words -----------------------------------------------------------------------


def _words(
    outcome: DistilTestOutcome,
    teacher: Side,
    student: Side,
    high: DistilScore,
    low: DistilScore,
    *,
    worse: Sequence[str],
    more_cases: int | None,
) -> tuple[str, str]:
    """The headline and the next best step."""
    who = "Together, the teachers are" if teacher.count > 1 else "The teacher is"
    match outcome:
        case DistilTestOutcome.PASSED:
            return f"{who} clearly better than the untuned student.", ""
        case DistilTestOutcome.STUDENT_GOOD_ENOUGH:
            return (
                f"Use a smaller stock model: {student.name} is already good enough.",
                f"Take {student.name} as it is. It passes the rules of this model line without "
                "any training, so there is no gap that would pay for a distillation.",
            )
        case DistilTestOutcome.TEACHER_FAILS:
            return (
                f"{teacher.name} fail the test themselves, so they cannot be the teachers."
                if teacher.count > 1
                else f"{teacher.name} fails the test itself, so it cannot be the teacher.",
                "Choose a better teacher, or look at the cases that failed: the test set may ask "
                "for something that no model can know. A student rarely gets better than the "
                "answers it learns from.",
            )
        case DistilTestOutcome.GAP_TOO_SMALL:
            return (
                f"{who} not better enough to learn from.",
                "Choose a better teacher, or tune the student on examples that experts approved.",
            )
        case DistilTestOutcome.NOT_ENOUGH_CASES:
            add = (
                f"Add about {more_cases:,} cases to the test set, if they go like those so far"
                if more_cases
                else "Add more cases to the test set"
            )
            return (
                f"There are not enough cases: {high.cases:,} cannot show whether the teacher is "
                "better enough.",
                f"{add}, then test again.",
            )
        case DistilTestOutcome.SOME_CATEGORIES:
            return (
                f"{who} better on the whole, but clearly worse in {_list(worse)}.",
                f"In {_list(worse)}, the student would learn worse answers than it gives today.",
            )
        case DistilTestOutcome.INCOMPLETE:
            who, score = (teacher.name, high) if high.errors >= low.errors else (student.name, low)
            return (
                f"The test says nothing yet: {score.errors:,} of {score.cases:,} answers of "
                f"{who} ended in an error.",
                "Open the test run under Evaluation, look at the errors, then test again.",
            )


def in_words(score: DistilScore) -> str:
    return f"{score.passed:,} of {score.cases:,} test cases ({number(score.rate)}%)"


def _round(share: float) -> float:
    return round(share * 100, 1) + 0.0  # never "-0"


def number(share: float) -> str:
    return f"{_round(share):g}"


def points(share: float) -> str:
    text = number(share)
    return f"{text} point" if text in ("1", "-1") else f"{text} points"


def _list(names: Sequence[str]) -> str:
    quoted = [f"“{name}”" for name in names]
    return quoted[0] if len(quoted) == 1 else f"{', '.join(quoted[:-1])} and {quoted[-1]}"
