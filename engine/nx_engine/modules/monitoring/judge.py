"""What the result of a test says about a live version. Only numbers go in and come out.

A drop counts only when it is larger than the uncertainty. Cases that ended in an error say
nothing about the model, so they never count for it, and never against it.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from math import sqrt

from nx_engine.contracts.evaluation import (
    Assessment,
    EvaluationRun,
    Rule,
    RuleResult,
    RuleStatus,
    RunState,
    Score,
)
from nx_engine.contracts.monitoring import (
    CheckFinding,
    CheckState,
    PartResult,
    StartKind,
    Trend,
)

MOST_ERRORS = 0.1
"""With a larger share of errors a test says too little, even when all limits hold (proposed)."""
Z = 1.959963984540054
"""For an interval that holds the true value in 95 of 100 cases."""


@dataclass(frozen=True, slots=True, kw_only=True)
class StartValue:
    """The result that later checks are compared with."""

    kind: StartKind
    run_id: str
    parts: tuple[PartResult, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class Verdict:
    state: CheckState
    parts: tuple[PartResult, ...] = ()
    findings: tuple[CheckFinding, ...] = ()
    reason: str | None = None
    next_step: str | None = None
    notes: tuple[str, ...] = ()


def results_of(run: EvaluationRun) -> tuple[PartResult, ...]:
    """All cases first, then each part. Blind cases are left out of the first one, because a
    check at a set time never uses them."""
    if run.score is None or run.score.rate is None:
        return ()
    rows: list[PartResult] = [_part(None, _without_blind(run.score, run.blind_score))]
    rows += [_part(it.name, it.score) for it in run.slices if it.score.rate is not None]
    return tuple(rows)


def _part(name: str | None, score: Score) -> PartResult:
    interval = score.interval
    return PartResult(
        name=name,
        cases=score.cases,
        passed=score.passed,
        errors=score.errors,
        rate=score.rate or 0.0,
        low=None if interval is None else interval.low,
        high=None if interval is None else interval.high,
    )


def _without_blind(score: Score, blind: Score | None) -> Score:
    if blind is None or blind.cases == 0 or blind.cases >= score.cases:
        return score
    cases, passed = score.cases - blind.cases, score.passed - blind.passed
    return Score(
        cases=cases,
        passed=passed,
        failed=score.failed - blind.failed,
        errors=score.errors - blind.errors,
        rate=passed / cases,
        interval=None,
    )


def limits(passed: float, cases: int, *, z: float = Z) -> tuple[float, float]:
    """Wilson's interval for a share, https://portal.mardi4nfdi.de/wiki/Publication:72060."""
    rate, square = passed / cases, z * z
    middle = (rate + square / (2 * cases)) / (1 + square / cases)
    half = z * sqrt(rate * (1 - rate) / cases + square / (4 * cases * cases)) / (1 + square / cases)
    return max(0.0, middle - half), min(1.0, middle + half)


@dataclass(frozen=True, slots=True)
class Share:
    """A counted share with its interval."""

    rate: float
    low: float
    high: float

    @classmethod
    def of(cls, passed: int, cases: int, *, z: float = Z) -> Share:
        return cls(passed / cases, *limits(passed, cases, z=z))


def difference(now: Share, start: Share) -> tuple[float, float, float]:
    """The change since the start, with an interval from the two intervals (Newcombe's
    method 10, https://doi.org/10.1002/(SICI)1097-0258(19980430)17:8<873::AID-SIM779>3.0.CO;2-I)."""
    change = now.rate - start.rate
    return (
        change,
        change - sqrt((now.rate - now.low) ** 2 + (start.high - start.rate) ** 2),
        change + sqrt((now.high - now.rate) ** 2 + (start.rate - start.low) ** 2),
    )


def compare(now: PartResult, start: PartResult) -> PartResult:
    """The change since the start, with its interval.

    It treats the two tests as if they had different cases. They mostly have the same ones, so
    the true uncertainty is smaller, and this never finds a drop that is not there more often
    than it says."""
    share = _share(now)
    change, change_low, change_high = difference(share, _share(start))
    trend = Trend.NO_CLEAR_CHANGE
    if change_high < 0:
        trend = Trend.WORSE
    elif change_low > 0:
        trend = Trend.BETTER
    return PartResult(
        name=now.name,
        cases=now.cases,
        passed=now.passed,
        errors=now.errors,
        rate=now.rate,
        low=share.low,
        high=share.high,
        start_rate=start.rate,
        change=change,
        change_low=change_low,
        change_high=change_high,
        trend=trend,
    )


def _share(part: PartResult) -> Share:
    if part.low is None or part.high is None:
        return Share(part.rate, *limits(part.passed, part.cases))
    return Share(part.rate, part.low, part.high)


def judge(run: EvaluationRun, assessment: Assessment | None, start: StartValue | None) -> Verdict:
    """``assessment`` is None when no limits could be read. That is said, and never hidden."""
    if run.state is not RunState.SUCCEEDED:
        because = run.failure_reason or (
            "Somebody stopped the test run."
            if run.state is RunState.CANCELLED
            else "The test run stopped."
        )
        return _not_run(because, "Open the test run, and repair what it names.")
    parts = results_of(run)
    if not parts:
        return _not_run("The test run ended without a result.", "Look at its test set.")
    if run.answers_reused:
        return _not_run(
            f"{run.answers_reused} of the answers came from an earlier test. So the check did not "
            "ask the version that runs now, and says nothing about it.",
            "Start the check again. If this happens each time, update the app.",
            parts,
        )
    known = {it.name: it for it in start.parts} if start is not None else {}
    parts = tuple(compare(it, known[it.name]) if it.name in known else it for it in parts)
    whole = parts[0]
    rules = () if assessment is None else assessment.rules
    unsure = [
        rule
        for rule in rules
        if rule.rule is Rule.JUDGE_CHECKED and rule.status is RuleStatus.FAILED
    ]
    if unsure:
        return _not_run(
            f"The judge cannot be trusted, so the result says nothing. {unsure[0].detail}",
            unsure[0].next_step or "Compare the judge with labels from people.",
            parts,
        )
    found = [*_below_limits(rules, parts, run), *_drops(parts, known)]
    real = _merged(finding for finding, by_errors in found if not by_errors)
    notes = _notes(whole, assessment, has_start=start is not None)
    if real:
        return Verdict(state=CheckState.WORSE, parts=parts, findings=real, notes=notes)
    if any(by_errors for _, by_errors in found) or whole.errors > MOST_ERRORS * whole.cases:
        return _not_run(
            f"{whole.errors} of {whole.cases} cases ended in an error, for example because the "
            "judge or the model gave no answer. So the result says nothing about the model.",
            "Open the test run, and look at the cases with an error.",
            parts,
        )
    return Verdict(state=CheckState.FINE, parts=parts, notes=notes)


def _not_run(reason: str, next_step: str, parts: tuple[PartResult, ...] = ()) -> Verdict:
    return Verdict(state=CheckState.NOT_RUN, reason=reason, next_step=next_step, parts=parts)


def _below_limits(
    rules: Sequence[RuleResult], parts: Sequence[PartResult], run: EvaluationRun
) -> Iterator[tuple[CheckFinding, bool]]:
    """What is below a limit of the policy, and whether errors alone could explain it."""
    by_name = {part.name: part for part in parts}
    for rule in rules:
        # A check at a set time never uses the blind cases.
        if rule.status is not RuleStatus.FAILED or rule.rule is Rule.BLIND_SET:
            continue
        finding = CheckFinding(
            key=f"limit:{rule.rule.value}:{rule.slice or ''}",
            title=f"Below the limit: {rule.title}",
            detail=rule.detail,
            slice=rule.slice,
        )
        part = by_name.get(rule.slice)
        by_errors = False
        if rule.rule is Rule.CRITICAL_CASES:
            by_errors = 0 < run.critical_failures <= parts[0].errors
        elif part is not None and part.errors and rule.unit == "rate" and rule.limit is not None:
            by_errors = (part.passed + part.errors) / part.cases >= rule.limit
        yield finding, by_errors


def _drops(
    parts: Sequence[PartResult], known: Mapping[str | None, PartResult]
) -> Iterator[tuple[CheckFinding, bool]]:
    """What is clearly worse than at the start, and whether errors alone could explain it."""
    for part in parts:
        if part.trend is not Trend.WORSE or part.start_rate is None:
            continue
        name = "All cases" if part.name is None else f"“{part.name}”"
        finding = CheckFinding(
            key=f"drop:{part.name or ''}",
            title=f"Clearly worse than at the start: {name}",
            detail=f"{_percent(part.rate)} of {part.cases} cases are right now. At the start it "
            f"was {_percent(part.start_rate)}.",
            slice=part.name,
        )
        yield finding, bool(part.errors) and not _is_worse_without_errors(part, known[part.name])


def _is_worse_without_errors(part: PartResult, start: PartResult) -> bool:
    passed = part.passed + part.errors
    low, high = limits(passed, part.cases)
    best = PartResult(
        name=part.name,
        cases=part.cases,
        passed=passed,
        errors=0,
        rate=passed / part.cases,
        low=low,
        high=high,
    )
    return compare(best, start).trend is Trend.WORSE


def _merged(findings: Iterator[CheckFinding]) -> tuple[CheckFinding, ...]:
    """A part that is below its limit is named once, although it also fell."""
    rows = list(findings)
    limited = {it.slice for it in rows if it.key.startswith("limit:slice_floor:")}
    return tuple(it for it in rows if not (it.key.startswith("drop:") and it.slice in limited))


def _notes(whole: PartResult, assessment: Assessment | None, *, has_start: bool) -> tuple[str, ...]:
    notes = []
    if whole.errors:
        many = whole.errors != 1
        notes.append(
            f"{whole.errors} {'cases' if many else 'case'} ended in an error and "
            f"{'count' if many else 'counts'} as not right."
        )
    if assessment is None or not assessment.rules:
        because = f" {assessment.summary}" if assessment is not None else ""
        notes.append(f"No limit of the policy was checked.{because}")
    if not has_start:
        notes.append("There was no earlier result to compare with.")
    return tuple(notes)


def _percent(share: float) -> str:
    return f"{share * 100:.1f}%"
