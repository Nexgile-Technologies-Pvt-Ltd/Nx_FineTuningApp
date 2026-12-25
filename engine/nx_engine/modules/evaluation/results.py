"""Turns the graded cases of a run into its results.

The three results of EVL-4 stay apart: the score against the source truth, the comparison
with the frontier reference and the one with the live version. Nothing here adds them up.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

from nx_engine.contracts.evaluation import (
    EvaluationRun,
    Interval,
    PairedComparison,
    Performance,
    ReferenceKind,
    ReferenceResult,
    RunComparison,
    RunState,
    Score,
    SliceResult,
)
from nx_engine.contracts.registry import Score as RegistryScore
from nx_engine.contracts.registry import ScoreAgainst
from nx_engine.modules.evaluation import stats
from nx_engine.modules.evaluation.answers import AnswerFacts, AnswerStatus
from nx_engine.modules.evaluation.graders import GradeStatus
from nx_engine.modules.evaluation.plan import REFERENCES, Plan, Side, SideName

SLICE_FLOOR = 0.80
"""The lowest pass rate of a slice (proposed in #151). The policy of a line can change it."""

IN_WORDS = {
    ReferenceKind.FRONTIER: "the frontier reference",
    ReferenceKind.LIVE: "the live version",
    ReferenceKind.BASE: "the base model",
}


@dataclass(frozen=True, slots=True, kw_only=True)
class RunCase:
    """What one side did on one case. It holds no text."""

    case_id: str
    status: GradeStatus
    slice: str
    critical: bool
    blind: bool
    group: str | None
    score: float | None = None

    @property
    def passed(self) -> bool:
        return self.status is GradeStatus.PASSED

    @property
    def undecided(self) -> bool:
        return self.status not in (GradeStatus.PASSED, GradeStatus.FAILED)


@dataclass(frozen=True, slots=True, kw_only=True)
class SideResult:
    side: Side
    cases: Sequence[RunCase]
    answers: Sequence[AnswerFacts]


def finish(
    run: EvaluationRun,
    plan: Plan,
    sides: Mapping[SideName, SideResult],
    *,
    blind_is_hidden: bool,
    notes: Sequence[str] = (),
    floor: float = SLICE_FLOOR,
) -> EvaluationRun:
    """`blind_is_hidden` is False once somebody opened the blind part: it then counts as open."""
    subject = sides[SideName.SUBJECT]
    results: dict[ReferenceKind, ReferenceResult] = {}
    by_slice: dict[ReferenceKind, Mapping[str, PairedComparison]] = {}
    for kind, name in REFERENCES.items():
        found = sides.get(name)
        if found is None:
            if name in plan.missing:
                results[kind] = ReferenceResult(
                    reference=kind, available=False, unavailable_reason=plan.missing[name]
                )
            continue
        results[kind] = _reference(kind, found, subject, run.id)
        by_slice[kind] = compare_slices(subject.cases, found.cases, who=IN_WORDS[kind])
    slices = [
        SliceResult(
            name=name,
            score=score_cases(cases),
            enough_cases=enough(cases, floor),
            against_frontier=by_slice.get(ReferenceKind.FRONTIER, {}).get(name),
            against_live=by_slice.get(ReferenceKind.LIVE, {}).get(name),
            against_base=by_slice.get(ReferenceKind.BASE, {}).get(name),
        )
        for name, cases in slices_of(subject.cases).items()
    ]
    blind = [case for case in subject.cases if case.blind] if blind_is_hidden else []
    critical = [case for case in subject.cases if case.critical]
    return replace(
        run,
        score=score_cases(subject.cases),
        blind_score=score_cases(blind) if blind else None,
        slices=tuple(slices),
        against_frontier=results.get(ReferenceKind.FRONTIER),
        against_live=results.get(ReferenceKind.LIVE),
        against_base=results.get(ReferenceKind.BASE),
        critical_cases=len(critical),
        critical_failures=sum(not case.passed for case in critical),
        performance=performance(subject.answers),
        answers_reused=sum(answer.run_id != run.id for answer in subject.answers),
        warnings=(*notes, *_warnings(sides.values())),
    )


def score_cases(cases: Sequence[RunCase]) -> Score:
    waiting = sum(case.status is GradeStatus.WAITING for case in cases)
    notes = []
    if waiting:
        notes.append(
            f"{waiting} {'case waits' if waiting == 1 else 'cases wait'} for a person to look at "
            "the answer. Until then they do not count as passed."
        )
    return stats.score(
        [case.passed for case in cases],
        errors=sum(case.undecided for case in cases),
        groups=[case.group for case in cases],
        warnings=notes,
    )


def enough(cases: Sequence[RunCase], floor: float) -> bool:
    """Whether a slice of this size could reach the floor at all, if every case passed."""
    worth = stats.effective([case.passed for case in cases], [case.group for case in cases])
    return worth.cases >= stats.cases_without_failure(floor)


def slices_of(cases: Iterable[RunCase]) -> dict[str, list[RunCase]]:
    found: dict[str, list[RunCase]] = {}
    for case in cases:
        found.setdefault(case.slice, []).append(case)
    return dict(sorted(found.items()))


def compare_cases(
    subject: Sequence[RunCase],
    reference: Sequence[RunCase],
    *,
    who: str,
    level: float = 1 - stats.CONFIDENCE,
) -> PairedComparison:
    """A case without a result of the reference is left out, and the text says how many.
    One without a result of the subject counts against the subject."""
    left_out = {case.case_id for case in reference if case.undecided}
    return stats.compare(
        {case.case_id: case.passed for case in subject if case.case_id not in left_out},
        {case.case_id: case.passed for case in reference if case.case_id not in left_out},
        who=who,
        left_out=len(left_out),
        level=level,
    )


def compare_slices(
    subject: Sequence[RunCase], reference: Sequence[RunCase], *, who: str
) -> dict[str, PairedComparison]:
    """Many slices at once make false alarms likely, so each has to be clearer (Holm)."""
    ours, theirs = slices_of(subject), slices_of(reference)
    first = {name: compare_cases(ours[name], theirs.get(name, []), who=who) for name in ours}
    levels = stats.holm({name: stats.mcnemar(c.fixed, c.broken) for name, c in first.items()})
    return {
        name: compare_cases(ours[name], theirs.get(name, []), who=who, level=levels[name])
        for name in ours
    }


def compare_runs(
    run: EvaluationRun,
    reference: EvaluationRun,
    cases_of: Callable[[str], Sequence[RunCase]],
) -> RunComparison:
    """The subject of one run against the subject of another one."""
    who = f"“{reference.subject.label}”"
    reason = None
    if any(one.state is not RunState.SUCCEEDED for one in (run, reference)):
        reason = "one of the two test runs has no result"
    elif run.test_set_id != reference.test_set_id:
        reason = "the two runs used different test sets"
    elif run.test_set_version != reference.test_set_version:
        reason = "the two runs used different versions of the test set"
    elif run.included_blind != reference.included_blind:
        reason = "only one of the two runs used the blind part"
    if reason is not None:
        return RunComparison(overall=stats.not_comparable(who, reason))
    ours, theirs = cases_of(run.id), cases_of(reference.id)
    return RunComparison(
        overall=compare_cases(ours, theirs, who=who), slices=compare_slices(ours, theirs, who=who)
    )


def _reference(
    kind: ReferenceKind, found: SideResult, subject: SideResult, run_id: str
) -> ReferenceResult:
    asked = sorted(answer.asked_at for answer in found.answers)
    versions = sorted({a.model_version for a in found.answers if a.model_version})
    return ReferenceResult(
        reference=kind,
        available=True,
        label=found.side.label,
        model_version=", ".join(versions) or None,
        answered_from=asked[0] if asked else None,
        answered_until=asked[-1] if asked else None,
        answers_reused=sum(answer.run_id != run_id for answer in found.answers),
        reference_score=score_cases(found.cases),
        comparison=compare_cases(subject.cases, found.cases, who=IN_WORDS[kind]),
        performance=performance(found.answers),
    )


def performance(answers: Sequence[AnswerFacts]) -> Performance:
    """None for everything that was not measured for all answers."""
    answered = [answer for answer in answers if answer.status is not AnswerStatus.ERROR]
    times = sorted(a.duration_ms for a in answered if a.duration_ms is not None)
    costs = [a.cost_micros for a in answered if a.cost_micros is not None]
    currencies = {a.currency for a in answered}
    timed = bool(answered) and len(times) == len(answered)
    priced = bool(answered) and len(costs) == len(answered) and len(currencies) == 1
    return Performance(
        latency_p50_ms=percentile(times, 0.50) if timed else None,
        latency_p95_ms=percentile(times, 0.95) if timed else None,
        cost_micros=sum(costs) if priced else None,
        cost_per_1000_cases_micros=round(sum(costs) * 1000 / len(costs)) if priced else None,
        currency=next(iter(currencies)) if priced else None,
    )


def percentile(ordered: Sequence[int], share: float) -> int:
    """The nearest rank: a time that was really measured, and never one in between."""
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)]


def _warnings(sides: Iterable[SideResult]) -> list[str]:
    notes: list[str] = []
    for found in sides:
        label = found.side.label
        cut = sum(answer.status is AnswerStatus.CUT for answer in found.answers)
        if cut:
            notes.append(
                f"{label}: {cut} {'answer was' if cut == 1 else 'answers were'} cut at "
                f"{found.side.settings.max_output_tokens} tokens. Allow longer answers if the "
                "result looks too low."
            )
        versions = {a.model_version for a in found.answers if a.model_version}
        if len(versions) > 1:
            notes.append(
                f"{label}: the model changed while the run asked it "
                f"({', '.join(sorted(versions))}). Run the evaluation again for a clean result."
            )
        if any(answer.sample_data for answer in found.answers):
            notes.append(f"{label}: these are made-up sample answers, and not from a real model.")
    return notes


def mean_score(cases: Sequence[RunCase]) -> tuple[float, Interval] | None:
    """The average of the graders' own scores, with an interval for averages (EVL-6)."""
    scored = [case for case in cases if case.score is not None]
    values = [float(case.score or 0) for case in scored]
    interval = stats.mean_interval(values, [case.group for case in scored])
    return None if interval is None else (sum(values) / len(values), interval)


def for_registry(run: EvaluationRun) -> list[RegistryScore]:
    """The summary that the registry shows with a version. Totals only, never a case."""
    scores: list[RegistryScore] = []

    def add(
        against: ScoreAgainst, value: float, interval: Interval, cases: int, name: str | None
    ) -> None:
        scores.append(
            RegistryScore(
                evaluation_id=run.id,
                test_set_version_id=f"{run.test_set_id}/{run.test_set_version}",
                against=against,
                value=value,
                low=interval.low,
                high=interval.high,
                cases=cases,
                measured_at=run.finished_at or run.created_at,
                slice_name=name,
            )
        )

    def truth(score: Score | None, name: str | None) -> None:
        if score is not None and score.rate is not None and score.interval is not None:
            add(ScoreAgainst.SOURCE_TRUTH, score.rate, score.interval, score.cases, name)

    def paired(against: ScoreAgainst, found: PairedComparison | None, name: str | None) -> None:
        # The registry keeps a share from 0 to 1. This one is the share of cases on which the
        # version is at least as good as the reference.
        if found is not None and found.cases:
            held = found.cases - found.broken
            low, high = stats.pass_interval(held, found.cases)
            interval = Interval(
                low=low, high=high, confidence=stats.CONFIDENCE, method=stats.CLOPPER_PEARSON
            )
            add(against, held / found.cases, interval, found.cases, name)

    truth(run.score, None)
    if run.against_frontier is not None:
        paired(ScoreAgainst.REFERENCE, run.against_frontier.comparison, None)
    if run.against_live is not None:
        paired(ScoreAgainst.LIVE, run.against_live.comparison, None)
    for part in run.slices:
        truth(part.score, part.name)
        paired(ScoreAgainst.REFERENCE, part.against_frontier, part.name)
        paired(ScoreAgainst.LIVE, part.against_live, part.name)
    return scores
