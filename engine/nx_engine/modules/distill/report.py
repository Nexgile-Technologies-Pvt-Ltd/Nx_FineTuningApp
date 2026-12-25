"""Whether the distillation was worth it: four models on the same test (DST-7).

Nothing here reads, stores or asks a model. The headline follows these rules, in this order, so
that bad news comes first:

1. Too many answers ended in an error, or the tests cannot be compared: nothing is said.
2. The student is worse than before its training.
3. An ordinary fine-tune is better.
4. The student is not clearly better than before.
5. An ordinary fine-tune is as good. It needs no teacher.
6. The student passed more cases than its teacher. The test may be the reason.
7. The share of the gap that is closed, when there is a gap.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from nx_engine.contracts.evaluation import (
    Difference,
    EvaluationRun,
    RunComparison,
)
from nx_engine.core.types import BigInt

from .closed import Closed, gap_closed
from .gap import (
    MOST_ERRORS,
    Change,
    DistilGap,
    DistilScore,
    difference_of,
    in_words,
    points,
    score_of,
    score_of_run,
    unpaired,
    wilson_95,
)
from .general import DistilColumnState, DistilGeneral, TestUsed
from .money import Answer


class DistilRole(StrEnum):
    UNTUNED = "untuned"
    """The student before any training."""
    ORDINARY = "ordinary"
    """The same model, trained on answers that people wrote."""
    STUDENT = "student"
    """The distilled one."""
    TEACHER = "teacher"


class DistilVerdict(StrEnum):
    INCOMPLETE = "incomplete"
    STUDENT_WORSE = "student_worse"
    ORDINARY_BETTER = "ordinary_better"
    NOT_BETTER = "not_better"
    ORDINARY_AS_GOOD = "ordinary_as_good"
    BETTER_THAN_TEACHER = "better_than_teacher"
    GAP_CLOSED = "gap_closed"
    BETTER = "better"
    """Better than before, and there is no gap to compare that with."""


class DistilColumn(Answer):
    """One of the four."""

    role: DistilRole
    name: str
    state: DistilColumnState
    reason: str | None
    next_step: str | None
    score: DistilScore | None
    low: float | None
    """With 95% confidence the true share of passed cases lies between `low` and `high`."""
    high: float | None
    student_is: Difference | None
    """The distilled student against this one, case by case."""
    student_lead: DistilGap | None
    """The distilled student minus this one, in points."""
    rows: int | None
    """The rows that it was trained on."""
    version_id: str | None
    training_run_id: str | None
    test_run_id: str | None
    cost_per_1000_micros: BigInt | None
    """What 1,000 answers cost in this test. None when nobody knows."""
    currency: str | None
    latency_p50_ms: int | None


class DistilClosed(Answer):
    """The share of the gap that is closed, in percent."""

    percent: float
    low: float
    high: float


class DistilLoss(StrEnum):
    """What to know about a category, the worst first."""

    WORSE_THAN_BEFORE = "worse_than_before"
    ORDINARY_BETTER = "ordinary_better"
    BEHIND_TEACHER = "behind_teacher"
    NOTHING_CLEAR = "nothing_clear"
    BETTER = "better"
    """Clearly better than before, and nobody else is clearly ahead."""


class DistilReportCategory(Answer):
    name: str
    scores: dict[DistilRole, DistilScore]
    loss: DistilLoss
    behind: float
    """The points between the student and the best of the others. Below 0 when it is the best."""
    teacher_name: str | None = None
    """The teacher of this category, when there are several."""


class DistilReport(Answer):
    is_final: bool
    """All tests have ended, and the text does not change any more."""
    verdict: DistilVerdict | None
    """None while something is still under way."""
    headline: str
    detail: str
    next_step: str
    test_set_id: str
    test_set_name: str
    test_set_version: int
    columns: list[DistilColumn]
    closed: DistilClosed | None
    why_no_ratio: str | None
    categories: list[DistilReportCategory]
    """The worst first."""
    notes: list[str]
    general: DistilGeneral | None = None
    """What happened to general skills. None when nobody asked for that test."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Entry:
    """What is known about one of the four."""

    role: DistilRole
    name: str
    state: DistilColumnState = DistilColumnState.WORKING
    reason: str | None = None
    next_step: str | None = None
    run: EvaluationRun | None = None
    """Its finished test. Only with the state `DONE`."""
    rows: int | None = None
    version_id: str | None = None
    training_run_id: str | None = None
    test_run_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Pairs:
    """The comparisons case by case."""

    student: Mapping[DistilRole, RunComparison] = field(default_factory=dict)
    """The distilled student against each of the others."""
    teacher: RunComparison | None = None
    """The teacher against the untuned student: the gap."""
    taught: RunComparison | None = None
    """The distilled student against the untuned one, only in the cases that have a teacher. None
    when that is all of them."""
    teacher_of: Mapping[str, str] = field(default_factory=dict)
    """The name of the teacher of each category, when there are several."""


def report_of(
    entries: Sequence[Entry],
    pairs: Pairs,
    test: TestUsed,
    *,
    notes: Sequence[str] = (),
    general: DistilGeneral | None = None,
) -> DistilReport:
    by_role = {entry.role: entry for entry in entries}
    scores = {
        role: score_of_run(entry.run) for role, entry in by_role.items() if entry.run is not None
    }
    ratio, why_not = _ratio(by_role, scores, pairs)
    waiting = [one for one in entries if one.state is DistilColumnState.WORKING]
    if waiting:
        verdict, headline, detail, next_step = None, _in_progress(waiting), "", ""
    else:
        verdict = _verdict(by_role, scores, pairs, ratio)
        headline, detail, next_step = _words(verdict, by_role, scores, pairs, ratio)
    return DistilReport(
        is_final=not waiting,
        verdict=verdict,
        headline=headline,
        detail=detail,
        next_step=next_step,
        test_set_id=test.id,
        test_set_name=test.name,
        test_set_version=test.version,
        columns=[_column(entry, scores, pairs) for entry in entries],
        closed=None
        if ratio is None
        else DistilClosed(
            percent=_percent(ratio.share), low=_percent(ratio.low), high=_percent(ratio.high)
        ),
        why_no_ratio=why_not,
        categories=_categories(by_role, pairs),
        notes=[
            *notes,
            *_about_cases_without_a_teacher(scores),
            *_about_the_ordinary_one(by_role, pairs, verdict),
        ],
        general=general,
    )


def _column(entry: Entry, scores: Mapping[DistilRole, DistilScore], pairs: Pairs) -> DistilColumn:
    score = scores.get(entry.role)
    low, high = (None, None) if score is None or not score.cases else wilson_95(score)
    lead = _lead(entry.role, scores, pairs)
    performance = None if entry.run is None else entry.run.performance
    return DistilColumn(
        role=entry.role,
        name=entry.name,
        state=entry.state,
        reason=entry.reason,
        next_step=entry.next_step,
        score=score,
        low=low,
        high=high,
        student_is=_is(pairs, entry.role),
        student_lead=None if lead is None else lead.gap,
        rows=entry.rows,
        version_id=entry.version_id,
        training_run_id=entry.training_run_id,
        test_run_id=entry.test_run_id,
        cost_per_1000_micros=None
        if performance is None
        else performance.cost_per_1000_cases_micros,
        currency=None if performance is None else performance.currency,
        latency_p50_ms=None if performance is None else performance.latency_p50_ms,
    )


def _lead(
    role: DistilRole, scores: Mapping[DistilRole, DistilScore], pairs: Pairs
) -> Change | None:
    """The distilled student minus this one."""
    compared = pairs.student.get(role)
    if compared is None or compared.overall.difference is Difference.NOT_COMPARABLE:
        return None
    return difference_of(compared.overall) or unpaired(scores[DistilRole.STUDENT], scores[role])


# --- the ratio ----------------------------------------------------------------------


def _ratio(
    by_role: Mapping[DistilRole, Entry], scores: Mapping[DistilRole, DistilScore], pairs: Pairs
) -> tuple[Closed | None, str | None]:
    """The share that is closed, or why there is none to show."""
    needed = (DistilRole.UNTUNED, DistilRole.STUDENT, DistilRole.TEACHER)
    if any(role not in scores for role in needed):
        return None, None
    gain = pairs.taught or pairs.student.get(DistilRole.UNTUNED)
    rest = pairs.student.get(DistilRole.TEACHER)
    if gain is None or rest is None or pairs.teacher is None:
        return None, "The tests were not compared case by case, so the share cannot be calculated."
    found = gap_closed(gain.overall, pairs.teacher.overall, rest.overall)
    if found is not None:
        return found, None
    teacher = by_role[DistilRole.TEACHER].name
    if pairs.teacher.overall.difference is Difference.WORSE:
        return None, (
            f"{teacher} did worse than the untuned student in this test, so there is no gap that "
            "could be closed."
        )
    return None, (
        f"The gap between {teacher} and the untuned student is too close to zero in this test. A "
        "share of it would mean nothing."
    )


# --- the verdict --------------------------------------------------------------------


def _is(pairs: Pairs, role: DistilRole) -> Difference | None:
    found = pairs.student.get(role)
    return None if found is None else found.overall.difference


def _verdict(
    by_role: Mapping[DistilRole, Entry],
    scores: Mapping[DistilRole, DistilScore],
    pairs: Pairs,
    ratio: Closed | None,
) -> DistilVerdict:
    before = _is(pairs, DistilRole.UNTUNED)
    if before in (None, Difference.NOT_COMPARABLE) or _with_errors(scores) is not None:
        return DistilVerdict.INCOMPLETE
    ordinary = _is(pairs, DistilRole.ORDINARY)
    if before is Difference.WORSE:
        return DistilVerdict.STUDENT_WORSE
    if ordinary is Difference.WORSE:
        return DistilVerdict.ORDINARY_BETTER
    if before is not Difference.BETTER:
        return DistilVerdict.NOT_BETTER
    if ordinary is Difference.NO_CLEAR_DIFFERENCE:
        return DistilVerdict.ORDINARY_AS_GOOD
    if ratio is None:
        return DistilVerdict.BETTER
    beyond = round(ratio.share * 100) > 100
    return DistilVerdict.BETTER_THAN_TEACHER if beyond else DistilVerdict.GAP_CLOSED


def _with_errors(scores: Mapping[DistilRole, DistilScore]) -> DistilRole | None:
    """One of the four whose score says little, because too many of its answers failed."""
    for role, score in scores.items():
        if score.cases == 0 or score.errors > MOST_ERRORS * score.cases:
            return role
    return None


# --- categories ---------------------------------------------------------------------

_WORST_FIRST = tuple(DistilLoss)


def _categories(by_role: Mapping[DistilRole, Entry], pairs: Pairs) -> list[DistilReportCategory]:
    student = by_role[DistilRole.STUDENT].run
    if student is None:
        return []
    names = [part.name for part in student.slices if part.score.cases]
    if len(names) < 2:  # One category is the whole test set again.
        return []
    found = []
    for name in names:
        scores = {
            role: score
            for role, entry in by_role.items()
            if entry.run is not None and (score := _slice_score(entry.run, name)) is not None
        }
        others = [score.rate for role, score in scores.items() if role is not DistilRole.STUDENT]
        best = max(others, default=0.0)
        found.append(
            DistilReportCategory(
                name=name,
                scores=scores,
                loss=_loss(name, pairs),
                behind=_percent(best - scores[DistilRole.STUDENT].rate),
                teacher_name=pairs.teacher_of.get(name),
            )
        )
    return sorted(
        found, key=lambda one: (_WORST_FIRST.index(one.loss), -one.behind, one.name.casefold())
    )


def _slice_score(run: EvaluationRun, name: str) -> DistilScore | None:
    part = next((one for one in run.slices if one.name == name and one.score.cases), None)
    return None if part is None else score_of(part.score)


def _loss(name: str, pairs: Pairs) -> DistilLoss:
    def difference(role: DistilRole) -> Difference | None:
        compared = pairs.student.get(role)
        one = None if compared is None else compared.slices.get(name)
        return None if one is None else one.difference

    for role, loss in (
        (DistilRole.UNTUNED, DistilLoss.WORSE_THAN_BEFORE),
        (DistilRole.ORDINARY, DistilLoss.ORDINARY_BETTER),
        (DistilRole.TEACHER, DistilLoss.BEHIND_TEACHER),
    ):
        if difference(role) is Difference.WORSE:
            return loss
    if difference(DistilRole.UNTUNED) is Difference.BETTER:
        return DistilLoss.BETTER
    return DistilLoss.NOTHING_CLEAR


# --- words --------------------------------------------------------------------------


def _in_progress(waiting: Sequence[Entry]) -> str:
    """What happens now. The ordinary fine-tune comes after the student."""
    now = next((one for one in waiting if one.role is DistilRole.STUDENT), waiting[0])
    return now.reason or f"{now.name} is not tested yet."


def _words(
    verdict: DistilVerdict,
    by_role: Mapping[DistilRole, Entry],
    scores: Mapping[DistilRole, DistilScore],
    pairs: Pairs,
    ratio: Closed | None,
) -> tuple[str, str, str]:
    """The headline, the numbers behind it, and the next best step."""
    teacher = by_role[DistilRole.TEACHER]

    def passed(role: DistilRole) -> str:
        return in_words(scores[role])

    def lead(role: DistilRole) -> str:
        found = _lead(role, scores, pairs)
        return "" if found is None else _lead_in_words(found)

    if verdict is DistilVerdict.INCOMPLETE:
        return _incomplete(by_role, scores, pairs)
    before = (
        f"It passed {passed(DistilRole.STUDENT)}, and before the training "
        f"{passed(DistilRole.UNTUNED)}. {lead(DistilRole.UNTUNED)}"
    ).strip()
    match verdict:
        case DistilVerdict.STUDENT_WORSE:
            return (
                "The student got worse.",
                before,
                "Do not release it. Look at the worst categories below, and read what the "
                "teacher wrote there: a student learns the mistakes of its teacher too.",
            )
        case DistilVerdict.ORDINARY_BETTER | DistilVerdict.ORDINARY_AS_GOOD:
            better = verdict is DistilVerdict.ORDINARY_BETTER
            return (
                f"An ordinary fine-tune was {'better' if better else 'as good'}, and it needs no "
                "teacher.",
                f"It passed {passed(DistilRole.ORDINARY)}, and the distilled student "
                f"{passed(DistilRole.STUDENT)}. {lead(DistilRole.ORDINARY)}".strip(),
                "Use the ordinary fine-tune. It is a version of this model line too."
                if better
                else "Prefer the ordinary fine-tune, because the next one costs nothing for a "
                "teacher. It is a version of this model line too.",
            )
        case DistilVerdict.NOT_BETTER:
            unclear = _is(pairs, DistilRole.UNTUNED) is Difference.NOT_ENOUGH_CASES
            return (
                "This test cannot show whether the student got better."
                if unclear
                else "The student did not get better.",
                before,
                "Add cases to the test set, then start again. Answers that were paid for are used "
                "again."
                if unclear
                else "Use the untuned model as it is, or tune it on answers that experts wrote.",
            )
        case DistilVerdict.BETTER_THAN_TEACHER:
            assert ratio is not None
            return (
                f"The student passed more cases than its teacher: {_share(ratio)}% of the gap is "
                "closed.",
                f"{_interval(ratio)} {before}",
                "Check the test before you trust this. Look for training rows that are close to "
                "test cases, and for graders that accept too much.",
            )
        case DistilVerdict.GAP_CLOSED:
            assert ratio is not None
            return (
                f"The student closed {_share(ratio)}% of the gap to {teacher.name}.",
                f"{_interval(ratio)} {before}",
                "Look at the categories below, the worst first. The student is a version of this "
                "model line, and goes through its rules before a release.",
            )
        case DistilVerdict.BETTER:
            return (
                "The student got better.",
                before,
                "Look at the categories below, the worst first. The student is a version of this "
                "model line, and goes through its rules before a release.",
            )


def _incomplete(
    by_role: Mapping[DistilRole, Entry], scores: Mapping[DistilRole, DistilScore], pairs: Pairs
) -> tuple[str, str, str]:
    look = "Open the test run under Evaluation, look at the reason, then test again."
    if (who := _with_errors(scores)) is not None:
        score = scores[who]
        return (
            "The test says nothing yet.",
            f"{score.errors:,} of {score.cases:,} answers of {by_role[who].name} ended in an error.",
            look,
        )
    found = pairs.student.get(DistilRole.UNTUNED)
    detail = "" if found is None else found.overall.detail
    return "The test says nothing yet.", detail or "The tests cannot be compared.", look


def _about_cases_without_a_teacher(scores: Mapping[DistilRole, DistilScore]) -> list[str]:
    """Several teachers, and one of them was left out because of its licence."""
    teacher, untuned = scores.get(DistilRole.TEACHER), scores.get(DistilRole.UNTUNED)
    if teacher is None or untuned is None or teacher.cases >= untuned.cases:
        return []
    return [
        f"The teachers answered for {teacher.cases:,} of the {untuned.cases:,} test cases, and the "
        "gap counts only those. The others are about categories whose teacher was left out."
    ]


def _about_the_ordinary_one(
    by_role: Mapping[DistilRole, Entry], pairs: Pairs, verdict: DistilVerdict | None
) -> list[str]:
    """What the headline leaves open about the ordinary fine-tune."""
    if verdict in (None, DistilVerdict.INCOMPLETE):
        return []
    entry = by_role[DistilRole.ORDINARY]
    if entry.state is not DistilColumnState.DONE:
        return [
            "There is no ordinary fine-tune to compare with, so nobody knows whether the same "
            "was possible without a teacher."
        ]
    if _is(pairs, DistilRole.ORDINARY) is Difference.NOT_ENOUGH_CASES:
        return [
            "An ordinary fine-tune may be as good. This test has too few cases to tell the two "
            "apart."
        ]
    return []


def _lead_in_words(found: Change) -> str:
    if found.change == 0:
        return f"There is no difference, and with 95% confidence it is {_between(found.gap)}."
    how = "more" if found.change > 0 else "less"
    return (
        f"That is {points(abs(found.change))} {how}, and with 95% confidence the true difference "
        f"is {_between(found.gap)}."
    )


def _between(gap: DistilGap) -> str:
    return f"between {gap.low:g} and {gap.high:g} points"


def _percent(share: float) -> float:
    return round(share * 100, 1)


def _share(ratio: Closed) -> str:
    """Whole percent. More would look more exact than a test is."""
    return f"{round(ratio.share * 100):,}"


def _interval(ratio: Closed) -> str:
    return (
        f"With 95% confidence, the true share is between {round(ratio.low * 100):,}% and "
        f"{round(ratio.high * 100):,}%."
    )
