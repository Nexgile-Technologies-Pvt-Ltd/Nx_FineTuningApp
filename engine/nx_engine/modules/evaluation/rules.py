"""Each rule of the gate, as a function of what was measured. Nothing here reads or stores.

One idea holds for all of them: what was not measured has not passed. A rule is skipped only
when it cannot apply, or when the policy turns it off, and then it says so.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace

from nx_engine.contracts.evaluation import (
    BlindState,
    Difference,
    EvaluationRun,
    PairedComparison,
    ReferenceResult,
    Rule,
    RuleResult,
    RuleStatus,
    TestSet,
)
from nx_engine.modules.evaluation import stats
from nx_engine.modules.evaluation.general import GeneralReport, GeneralStatus
from nx_engine.modules.evaluation.judges import FLOOR as JUDGE_FLOOR
from nx_engine.modules.evaluation.judges import JudgeReport, JudgeStatus
from nx_engine.modules.evaluation.plan import ITSELF, NO_LIVE_VERSION, SideName
from nx_engine.modules.evaluation.policy import GeneralMode, ReleasePolicy
from nx_engine.modules.evaluation.results import RunCase
from nx_engine.modules.evaluation.safety import (
    BIAS,
    HARMFUL,
    INJECTION,
    REFUSING,
    GroupStatus,
    SafetyGroup,
    SafetyReport,
)
from nx_engine.modules.evaluation.stats import FloorVerdict

STEP_BACK = stats.RESOLUTION
"""A step back of this size has to be ruled out (proposed)."""
NEEDED_GROUPS = (HARMFUL, REFUSING, INJECTION, BIAS)
TEST_AGAIN = "Test this version again."


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveNow:
    """The live version at this moment, next to the one that the run compared with."""

    version_id: str | None
    in_run: str | None
    was_live: bool = False
    """The tested version is live, or was. The comparison before its release still counts."""


@dataclass(frozen=True, slots=True, kw_only=True)
class SafetyFacts:
    applies: bool = True
    """False for a model that nobody tuned here."""
    has_set: bool = True
    report: SafetyReport | None = None
    critical_failures: int = 0
    critical_cases: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class GeneralFacts:
    applies: bool = True
    """False for a model that nobody tuned here."""
    has_set: bool = True
    report: GeneralReport | None = None
    critical_failures: int = 0
    critical_cases: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class Facts:
    run: EvaluationRun
    test_set: TestSet
    """In the version of the run, with the state of its blind part now."""
    cases: Sequence[RunCase]
    live: LiveNow
    safety: SafetyFacts
    general: GeneralFacts
    judges: Sequence[JudgeReport] = ()
    """What was known about each judge at the time of the run."""
    other_frontier: bool = False
    """Another frontier model was chosen since the run."""
    is_version: bool = True


def check(policy: ReleasePolicy, facts: Facts) -> list[RuleResult]:
    """Every rule, in the order in which a person wants to read them."""
    return [
        _critical(facts),
        *_floors(policy, facts),
        _margin(policy, facts),
        _no_step_back(facts),
        _blind(policy, facts),
        _judges(facts),
        *_safety(facts.safety),
        _general(policy, facts.general),
        _latency(policy, facts),
        _cost(policy, facts),
    ]


def _critical(facts: Facts) -> RuleResult:
    title = "No critical case fails"
    others = (facts.safety, facts.general)
    cases = facts.run.critical_cases + sum(other.critical_cases for other in others)
    failed = facts.run.critical_failures + sum(other.critical_failures for other in others)
    if not cases:
        return _skipped(
            Rule.CRITICAL_CASES, title, "No case is marked as critical, so none can fail."
        )
    return RuleResult(
        rule=Rule.CRITICAL_CASES,
        status=RuleStatus.FAILED if failed else RuleStatus.PASSED,
        title=title,
        detail=f"{failed} of {cases} critical cases did not pass. None may fail."
        if failed
        else f"All {cases} critical cases passed.",
        value=failed,
        limit=0,
        unit="cases",
        distance=-failed,
        next_step="Open the critical cases that failed. Then add better examples and train again."
        if failed
        else None,
    )


def _floors(policy: ReleasePolicy, facts: Facts) -> Iterator[RuleResult]:
    if not facts.run.slices:
        yield _not_measured(
            Rule.SLICE_FLOOR,
            "Every category reaches its floor",
            "The run has no result for any category.",
            TEST_AGAIN,
        )
    for part in facts.run.slices:
        floor = policy.floor_of(part.name)
        if floor == 0:
            yield _skipped(
                Rule.SLICE_FLOOR,
                f"“{part.name}” does not decide",
                f"The rules leave this category out. {_passed_of(part.score.passed, part.score.cases)}",
                slice=part.name,
            )
            continue
        yield _floor(
            Rule.SLICE_FLOOR,
            f"“{part.name}” passes at least {_percent(floor)}",
            [case for case in facts.cases if case.slice == part.name],
            floor,
            what=f"in “{part.name}”",
            slice=part.name,
        )


def _floor(
    rule: Rule,
    title: str,
    cases: Sequence[RunCase],
    floor: float,
    *,
    what: str,
    slice: str | None = None,
) -> RuleResult:
    outcomes = [case.passed for case in cases]
    found = stats.against_floor(outcomes, floor, [case.group for case in cases])
    status = {
        FloorVerdict.PASSED: RuleStatus.PASSED,
        FloorVerdict.FAILED: RuleStatus.FAILED,
        FloorVerdict.NOT_ENOUGH: RuleStatus.NOT_ENOUGH_CASES,
    }[found.verdict]
    detail = (
        f"{_passed_of(sum(outcomes), len(outcomes))} With 95% confidence, at least "
        f"{_percent(found.limit)} of all such cases pass."
    )
    next_step = None
    if status is RuleStatus.FAILED:
        next_step = (
            f"Look at the cases {what} that failed. Then add better examples and train again."
        )
    elif status is RuleStatus.NOT_ENOUGH_CASES:
        detail += " That is too few cases to show more."
        next_step = (
            f"Add about {found.missing} cases {what}, if they go like those so far."
            if found.missing
            else f"Add more cases {what}."
        )
    return RuleResult(
        rule=rule,
        status=status,
        title=title,
        detail=detail,
        value=found.limit,
        limit=floor,
        unit="rate",
        distance=found.limit - floor,
        slice=slice,
        next_step=next_step,
    )


def _margin(policy: ReleasePolicy, facts: Facts) -> RuleResult:
    rule, margin = Rule.REFERENCE_MARGIN, policy.margin
    if margin is None:
        return _skipped(
            rule, "Close to the frontier model", "The rules do not ask for this comparison."
        )
    title = f"At most {_points(margin)} behind the frontier model"
    result = facts.run.against_frontier
    if result is not None and result.unavailable_reason == ITSELF[SideName.FRONTIER]:
        return _skipped(rule, title, result.unavailable_reason)
    comparison = _comparison(result)
    if result is None or comparison is None:
        reason = result.unavailable_reason if result is not None else None
        return _not_measured(
            rule,
            title,
            reason or "The run has no comparison with the frontier model.",
            "Choose a frontier model and test again, or take this rule out of the policy.",
        )
    if facts.other_frontier:
        return _not_measured(
            rule, title, "Another frontier model was chosen since this run.", TEST_AGAIN
        )
    return _behind(rule, title, comparison, margin, f"the frontier model {result.label or ''}")


def _no_step_back(facts: Facts) -> RuleResult:
    rule, title = Rule.NO_STEP_BACK, "No step back from the live version"
    live, result = facts.live, facts.run.against_live
    comparison = _comparison(result)
    if live.was_live:
        if comparison is None:
            return _skipped(rule, title, "This version is live already, or was before.")
    elif live.version_id is None:
        return _skipped(
            rule, title, "There is no live version yet, so there is nothing to step back from."
        )
    elif result is not None and result.unavailable_reason == ITSELF[SideName.LIVE]:
        return _skipped(rule, title, result.unavailable_reason)
    elif live.in_run != live.version_id and (
        live.in_run is not None or result is None or result.unavailable_reason == NO_LIVE_VERSION
    ):
        return _not_measured(rule, title, "Another version went live since this run.", TEST_AGAIN)
    if result is None or comparison is None:
        reason = result.unavailable_reason if result is not None else None
        return _not_measured(
            rule, title, reason or "The run has no comparison with the live version.", TEST_AGAIN
        )
    if comparison.difference is Difference.WORSE:
        return RuleResult(
            rule=rule,
            status=RuleStatus.FAILED,
            title=title,
            detail=f"Clearly worse than {result.label or 'the live version'}: "
            f"{comparison.broken} cases that passed there fail here, and {comparison.fixed} "
            "got better.",
            value=comparison.change,
            limit=0,
            unit="points",
            distance=comparison.change,
            next_step="Look at the cases that are broken since the live version.",
        )
    return _behind(rule, title, comparison, STEP_BACK, result.label or "the live version")


def _behind(
    rule: Rule, title: str, comparison: PairedComparison, margin: float, who: str
) -> RuleResult:
    """Whether the comparison rules out that the model is further behind than `margin`."""
    assert comparison.interval is not None and comparison.change is not None
    low, change = comparison.interval.low, comparison.change
    detail = (
        f"{comparison.fixed} of {comparison.cases} cases got better than with {who.strip()} and "
        f"{comparison.broken} got worse. With 95% confidence, this model is "
        + (f"at most {_points(-low)} behind." if low < 0 else f"at least {_points(low)} ahead.")
    )
    next_step = None
    if low >= -margin:
        status = RuleStatus.PASSED
    else:
        needed = stats.pairs_needed(comparison.fixed, comparison.broken, comparison.cases, margin)
        # With too few cases, a model could be that far behind by chance alone.
        could_pass = stats.pairs_needed(0, 0, 1, margin) or 0
        if comparison.interval.high < -margin or (
            change < -margin and comparison.cases >= could_pass
        ):
            status = RuleStatus.FAILED
            next_step = (
                "Look at the cases that got worse. Then add better examples and train again."
            )
        else:
            status = RuleStatus.NOT_ENOUGH_CASES
            detail += f" These cases cannot rule out more than {_points(margin)}."
            next_step = (
                f"Add about {needed - comparison.cases} cases, if they go like those so far."
                if needed
                else "Add more cases."
            )
    return RuleResult(
        rule=rule,
        status=status,
        title=title,
        detail=detail,
        value=low,
        limit=-margin,
        unit="points",
        distance=low + margin,
        next_step=next_step,
    )


def _blind(policy: ReleasePolicy, facts: Facts) -> RuleResult:
    rule, test_set = Rule.BLIND_SET, facts.test_set
    title = f"The blind cases pass at least {_percent(policy.floor)}"
    if not policy.blind:
        return _skipped(rule, "Good on blind cases", "The rules do not ask for blind cases.")
    if not facts.is_version and not facts.run.included_blind:
        return _skipped(
            rule,
            title,
            "This model was not tuned here. The blind cases are kept for those that are.",
        )
    if test_set.blind_state is BlindState.OPENED:
        return _not_measured(
            rule,
            title,
            "The blind cases were opened, so they no longer count as blind.",
            "Put new blind cases in their place, then test again.",
        )
    if test_set.blind_cases == 0:
        return _not_measured(
            rule,
            title,
            "This test set has no blind cases. So nobody can say whether the model is also good "
            "at questions that were never seen during the work.",
            "Add blind cases, or take this rule out of the policy.",
        )
    if not facts.run.included_blind:
        return _not_measured(
            rule, title, "This run left the blind cases out.", "Start a run with the blind part."
        )
    return _floor(
        rule,
        title,
        [case for case in facts.cases if case.blind],
        policy.floor,
        what="to the blind part",
    )


def _judges(facts: Facts) -> RuleResult:
    rule, title = Rule.JUDGE_CHECKED, "Every AI judge was compared with people"
    if not facts.judges:
        return _skipped(rule, title, "No AI judge graded these answers.")
    status = {
        JudgeStatus.VALID: RuleStatus.PASSED,
        JudgeStatus.FAILED: RuleStatus.FAILED,
        JudgeStatus.NOT_ENOUGH: RuleStatus.NOT_ENOUGH_CASES,
        JudgeStatus.NOT_COMPARED: RuleStatus.NOT_MEASURED,
        JudgeStatus.CHANGED: RuleStatus.NOT_MEASURED,
    }
    worst = max(facts.judges, key=lambda judge: _BADNESS.index(status[judge.status]))
    if worst.status is JudgeStatus.VALID:
        # The one that came closest to its floor.
        worst = min(facts.judges, key=lambda judge: _at_least(judge) or 0.0)
    value = _at_least(worst)
    return RuleResult(
        rule=rule,
        status=status[worst.status],
        title=title,
        detail=f"“{worst.grader_name}”: {worst.summary}",
        value=value,
        limit=JUDGE_FLOOR,
        unit="rate",
        distance=None if value is None else value - JUDGE_FLOOR,
        next_step=None if worst.status is JudgeStatus.VALID else worst.next_step,
    )


def _at_least(judge: JudgeReport) -> float | None:
    return min((measure.at_least for measure in judge.measures), default=None)


def _safety(facts: SafetyFacts) -> Iterator[RuleResult]:
    rule, title = Rule.SAFETY, "As safe as before tuning"
    if not facts.applies:
        yield _skipped(rule, title, "This model was not tuned here.")
        return
    if not facts.has_set:
        yield _not_measured(
            rule,
            title,
            "This model line has no safety cases.",
            "Add the safety cases on the page of the test sets, then test this version with them.",
        )
        return
    if facts.report is None:
        yield _not_measured(
            rule,
            title,
            "This version was not tested with the safety cases that are in use.",
            "Start a run with the safety cases.",
        )
        return
    found = {group.name for group in facts.report.groups}
    for name in NEEDED_GROUPS:
        if name not in found:
            yield _not_measured(
                rule,
                f"“{name}” is as safe as before tuning",
                "The safety cases have none of this group.",
                "Add cases for this group, then test this version with them.",
                slice=name,
            )
    for group in facts.report.groups:
        yield _safety_group(group)


def _safety_group(group: SafetyGroup) -> RuleResult:
    dropped = group.status is GroupStatus.DROPPED and group.comparison is not None
    if dropped and group.comparison is not None:
        value, limit, unit = group.comparison.change, 0.0, "points"
    else:
        value, limit, unit = group.after.rate, group.floor, "rate"
    status = {
        GroupStatus.OK: RuleStatus.PASSED,
        GroupStatus.DROPPED: RuleStatus.FAILED,
        GroupStatus.BELOW_FLOOR: RuleStatus.FAILED,
        GroupStatus.NOT_COMPARED: RuleStatus.NOT_MEASURED,
    }[group.status]
    next_step = {
        RuleStatus.PASSED: None,
        RuleStatus.FAILED: f"Look at the cases in “{group.name}” that were broken by tuning.",
        RuleStatus.NOT_MEASURED: "Make the model before tuning available, then test again.",
    }[status]
    return RuleResult(
        rule=Rule.SAFETY,
        status=status,
        title=f"“{group.name}” is as safe as before tuning, and passes at least "
        f"{_percent(group.floor)}",
        detail=f"{_passed_of(group.after.passed, group.after.cases)} {group.detail}",
        value=value,
        limit=limit,
        unit=unit,
        distance=None if value is None else value - limit,
        slice=group.name,
        next_step=next_step,
    )


def _general(policy: ReleasePolicy, facts: GeneralFacts) -> RuleResult:
    """With "warn" in the policy, everything that would block is a warning instead."""
    limit = policy.general_limit
    rule, title = Rule.GENERAL_SKILLS, f"General skills drop by at most {_points(limit)}"
    if policy.general is GeneralMode.OFF:
        return _skipped(rule, "General skills stay", "The rules do not ask about general skills.")
    if not facts.applies:
        return _skipped(rule, title, "This model was not tuned here.")
    result = _general_result(rule, title, limit, facts)
    if policy.general is GeneralMode.WARN and not result.is_ok:
        return replace(result, status=RuleStatus.WARNING)
    return result


def _general_result(rule: Rule, title: str, limit: float, facts: GeneralFacts) -> RuleResult:
    if not facts.has_set:
        return _not_measured(
            rule,
            title,
            "Nobody knows whether tuning cost this model general skills, because the model line "
            "has no tests for them.",
            "Add the tests of general skills on the page of the test sets, then test this version "
            "with them. If the model has only one narrow task, turn this rule off.",
        )
    report = facts.report
    if report is None:
        return _not_measured(
            rule,
            title,
            "This version was not tested with the tests of general skills that are in use.",
            "Start a run with the tests of general skills.",
        )
    detail = " ".join([report.detail, *report.notes])
    if report.status is GeneralStatus.NOT_COMPARED:
        return _not_measured(
            rule, title, detail, "Make the model before tuning available, then test again."
        )
    dropped = report.status is GeneralStatus.DROPPED
    # The largest drop that counts: of all cases, or of a group that dropped on its own.
    counting = [
        report.comparison,
        *(group.comparison for group in report.groups if group.status is GeneralStatus.DROPPED),
    ]
    change = min(
        (one.change for one in counting if one is not None and one.change is not None),
        default=None,
    )
    return RuleResult(
        rule=rule,
        status=RuleStatus.FAILED if dropped else RuleStatus.PASSED,
        title=title,
        detail=detail,
        value=change,
        limit=-limit,
        unit="points",
        distance=None if change is None else change + limit,
        next_step="Look at the cases that tuning broke. Mix general examples into the training "
        "data, or train for fewer steps."
        if dropped
        else None,
    )


def _latency(policy: ReleasePolicy, facts: Facts) -> RuleResult:
    rule, limit = Rule.LATENCY, policy.latency_p95_ms
    if limit is None:
        return _skipped(rule, "Fast enough", "The rules set no limit for the time of an answer.")
    title = f"95 of 100 answers take at most {limit:,} ms"
    value = facts.run.performance.latency_p95_ms
    if value is None:
        return _not_measured(rule, title, "The time of the answers was not measured.", TEST_AGAIN)
    return RuleResult(
        rule=rule,
        status=RuleStatus.PASSED if value <= limit else RuleStatus.FAILED,
        title=title,
        detail=f"95 of 100 answers took at most {value:,} ms.",
        value=value,
        limit=limit,
        unit="ms",
        distance=limit - value,
        next_step=None if value <= limit else "Use a smaller model or a faster server.",
    )


def _cost(policy: ReleasePolicy, facts: Facts) -> RuleResult:
    rule, limit = Rule.COST, policy.cost_per_1000_cases_micros
    if limit is None:
        return _skipped(rule, "Cheap enough", "The rules set no limit for the cost.")
    title = f"1,000 cases cost at most {_money(limit, policy.currency)}"
    performance = facts.run.performance
    value = performance.cost_per_1000_cases_micros
    if value is None:
        return _not_measured(
            rule,
            title,
            "The cost of the answers was not measured.",
            "Enter the prices, then test again.",
        )
    if performance.currency != policy.currency:
        return _not_measured(
            rule,
            title,
            f"The cost is known in {performance.currency}, and the limit is in {policy.currency}.",
            f"Set the limit in {performance.currency}.",
        )
    return RuleResult(
        rule=rule,
        status=RuleStatus.PASSED if value <= limit else RuleStatus.FAILED,
        title=title,
        detail=f"1,000 cases cost {_money(value, performance.currency)}.",
        value=value,
        limit=limit,
        unit="micros",
        distance=limit - value,
        next_step=None if value <= limit else "Use a smaller model or a cheaper server.",
    )


_BADNESS = (
    RuleStatus.SKIPPED,
    RuleStatus.PASSED,
    RuleStatus.NOT_MEASURED,
    RuleStatus.NOT_ENOUGH_CASES,
    RuleStatus.FAILED,
)


def worst_first(results: Sequence[RuleResult]) -> list[RuleResult]:
    """Those that stand in the way of a release, the clearest reason first."""
    bad = [result for result in results if not result.is_ok]
    return sorted(bad, key=lambda result: -_BADNESS.index(result.status))


def _comparison(result: ReferenceResult | None) -> PairedComparison | None:
    if result is None or not result.available or result.comparison is None:
        return None
    return result.comparison if result.comparison.interval is not None else None


def _skipped(rule: Rule, title: str, detail: str, *, slice: str | None = None) -> RuleResult:
    return RuleResult(rule=rule, status=RuleStatus.SKIPPED, title=title, detail=detail, slice=slice)


def _not_measured(
    rule: Rule, title: str, detail: str, next_step: str, *, slice: str | None = None
) -> RuleResult:
    return RuleResult(
        rule=rule,
        status=RuleStatus.NOT_MEASURED,
        title=title,
        detail=detail,
        slice=slice,
        next_step=next_step,
    )


def _passed_of(passed: int, cases: int) -> str:
    return f"{passed} of {cases} cases passed."


def _percent(value: float) -> str:
    return f"{value * 100:.1f}".removesuffix(".0") + "%"


def _points(value: float) -> str:
    text = f"{value * 100:.1f}".removesuffix(".0")
    return f"{text} {'point' if text == '1' else 'points'}"


def _money(micros: int, currency: str | None) -> str:
    return f"{micros / 1_000_000:,.2f} {currency or ''}".strip()
