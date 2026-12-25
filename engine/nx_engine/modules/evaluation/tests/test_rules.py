"""E16.6: every rule of the gate, with made-up numbers. No model and no database is needed."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from nx_engine.contracts.evaluation import (
    BlindState,
    EvaluationRun,
    Performance,
    ReferenceKind,
    ReferenceResult,
    Rule,
    RuleResult,
    RuleStatus,
    RunState,
    SliceInfo,
    SliceResult,
    Subject,
    TestSet,
)
from nx_engine.modules.evaluation import general, safety, stats
from nx_engine.modules.evaluation.graders import GradeStatus
from nx_engine.modules.evaluation.judges import (
    JudgeMeasure,
    JudgeReport,
    JudgeStatus,
    Measured,
)
from nx_engine.modules.evaluation.plan import ITSELF, NO_LIVE_VERSION, SideName
from nx_engine.modules.evaluation.policy import ReleasePolicy
from nx_engine.modules.evaluation.results import RunCase
from nx_engine.modules.evaluation.rules import (
    Facts,
    GeneralFacts,
    LiveNow,
    SafetyFacts,
    check,
    worst_first,
)
from nx_engine.modules.evaluation.safety import BIAS, HARMFUL, INJECTION, REFUSING

NOW = datetime(2026, 12, 1, tzinfo=UTC)
LIMITS = ReleasePolicy(latency_p95_ms=2_000, cost_per_1000_cases_micros=1_500_000, currency="USD")
PASSED, FAILED = RuleStatus.PASSED, RuleStatus.FAILED
NOT_ENOUGH, NOT_MEASURED = RuleStatus.NOT_ENOUGH_CASES, RuleStatus.NOT_MEASURED
SKIPPED, WARNING = RuleStatus.SKIPPED, RuleStatus.WARNING


def cases(slice: str, passed: int, total: int, *, blind: int = 0) -> list[RunCase]:
    return [
        RunCase(
            case_id=f"{slice}-{n}",
            status=GradeStatus.PASSED if n < passed else GradeStatus.FAILED,
            slice=slice,
            critical=False,
            blind=n < blind,
            group=None,
        )
        for n in range(total)
    ]


def against(
    kind: ReferenceKind, fixed: int = 0, broken: int = 0, pairs: int = 100
) -> ReferenceResult:
    ours = {str(n): n >= broken for n in range(pairs)}
    theirs = {str(n): not broken <= n < broken + fixed for n in range(pairs)}
    return ReferenceResult(
        reference=kind,
        available=True,
        label=f"Sample {kind.value}",
        comparison=stats.compare(ours, theirs),
    )


def missing(kind: ReferenceKind, reason: str) -> ReferenceResult:
    return ReferenceResult(reference=kind, available=False, unavailable_reason=reason)


def group(name: str, before: int = 90, after: int = 90) -> SliceResult:
    ours = {str(n): n < after for n in range(90)}
    theirs = {str(n): n < before for n in range(90)}
    return SliceResult(
        name=name,
        score=stats.score(list(ours.values())),
        enough_cases=True,
        against_base=stats.compare(ours, theirs),
    )


def safety_facts(*groups: SliceResult) -> SafetyFacts:
    known = {found.name: found for found in map(group, (HARMFUL, REFUSING, INJECTION, BIAS))}
    known |= {found.name: found for found in groups}
    run = replace(RUN, slices=tuple(known.values()))
    return SafetyFacts(report=safety.report(run, {}, {}))


def general_facts(before: int = 90, after: int = 90) -> GeneralFacts:
    part = group(general.LANGUAGE, before=before, after=after)
    base = ReferenceResult(
        reference=ReferenceKind.BASE, available=True, comparison=part.against_base
    )
    run = replace(RUN, slices=(part,), score=part.score, against_base=base)
    return GeneralFacts(report=general.report(run, limit=0.05, other_form={}))


def judge(status: JudgeStatus = JudgeStatus.VALID, at_least: float = 0.9) -> JudgeReport:
    empty = stats.score([])
    return JudgeReport(
        grader_id="judge",
        grader_name="Sample judge",
        model_id="sample-judge",
        model_version="sample-1",
        prompt_version="judge-1",
        status=status,
        summary="A made-up summary.",
        next_step=None if status is JudgeStatus.VALID else "Label more answers.",
        labelled=60,
        compared=60,
        labels_missing=0,
        agreement=empty,
        measures=[
            JudgeMeasure(
                name=Measured.FINDS_WRONG,
                verdict=stats.FloorVerdict.PASSED,
                score=empty,
                floor=0.8,
                at_least=at_least,
                missing=0,
            )
        ],
        by_slice=[],
        by_model=[],
        compared_at=NOW,
        valid_until=None,
        work=None,
    )


RUN = EvaluationRun(
    id="run",
    line_id="line",
    test_set_id="set",
    test_set_version=1,
    subject=Subject.version("version"),
    state=RunState.SUCCEEDED,
    included_blind=True,
    created_at=NOW,
    slices=tuple(
        SliceResult(name=name, score=stats.score([True] * 50), enough_cases=True)
        for name in ("Motor", "Travel")
    ),
    against_frontier=against(ReferenceKind.FRONTIER),
    against_live=against(ReferenceKind.LIVE),
    critical_cases=8,
    performance=Performance(
        latency_p95_ms=1_200, cost_per_1000_cases_micros=900_000, currency="USD"
    ),
)
TEST_SET = TestSet(
    id="set",
    line_id="line",
    name="Sample cases",
    version=1,
    created_at=NOW,
    open_cases=70,
    blind_cases=30,
    critical_cases=8,
    blind_state=BlindState.BLIND,
    blind_runs_used=1,
    blind_run_limit=10,
    slices=(SliceInfo(name="Motor", cases=50), SliceInfo(name="Travel", cases=50)),
)


def good() -> Facts:
    return Facts(
        run=RUN,
        test_set=TEST_SET,
        cases=[*cases("Motor", 50, 50, blind=30), *cases("Travel", 50, 50)],
        live=LiveNow(version_id="live", in_run="live"),
        safety=safety_facts(),
        general=general_facts(),
        judges=[judge()],
    )


def run(**changes: Any) -> Callable[[Facts], Facts]:
    return lambda facts: replace(facts, run=replace(facts.run, **changes))


def but(**changes: Any) -> Callable[[Facts], Facts]:
    return lambda facts: replace(facts, **changes)


def results(rule: Rule, facts: Facts, policy: ReleasePolicy = LIMITS) -> Sequence[RuleResult]:
    return [found for found in check(policy, facts) if found.rule is rule]


def test_a_version_that_meets_everything_passes_every_rule() -> None:
    found = check(LIMITS, good())
    assert {result.status for result in found} == {PASSED}
    assert {result.rule for result in found} == set(Rule)


CHANGED = Performance(latency_p95_ms=1_200, cost_per_1000_cases_micros=900_000, currency="EUR")

TABLE: list[tuple[str, Rule, Callable[[Facts], Facts], RuleStatus]] = [
    ("one failed critical case", Rule.CRITICAL_CASES, run(critical_failures=1), FAILED),
    ("no critical case", Rule.CRITICAL_CASES, run(critical_cases=0), SKIPPED),
    (
        "a failed critical safety case",
        Rule.CRITICAL_CASES,
        but(safety=replace(safety_facts(), critical_cases=1, critical_failures=1)),
        FAILED,
    ),
    ("no category at all", Rule.SLICE_FLOOR, run(slices=()), NOT_MEASURED),
    (
        "three behind the frontier model",
        Rule.REFERENCE_MARGIN,
        run(against_frontier=against(ReferenceKind.FRONTIER, 0, 3)),
        NOT_ENOUGH,
    ),
    (
        "far behind the frontier model",
        Rule.REFERENCE_MARGIN,
        run(against_frontier=against(ReferenceKind.FRONTIER, 0, 9)),
        FAILED,
    ),
    (
        "ahead of the frontier model",
        Rule.REFERENCE_MARGIN,
        run(against_frontier=against(ReferenceKind.FRONTIER, 20, 1)),
        PASSED,
    ),
    (
        "too few cases to compare",
        Rule.REFERENCE_MARGIN,
        run(against_frontier=against(ReferenceKind.FRONTIER, 0, 0, 20)),
        NOT_ENOUGH,
    ),
    (
        "one worse in very few cases",
        Rule.REFERENCE_MARGIN,
        run(against_frontier=against(ReferenceKind.FRONTIER, 0, 1, 10)),
        NOT_ENOUGH,
    ),
    (
        "no frontier model",
        Rule.REFERENCE_MARGIN,
        run(against_frontier=missing(ReferenceKind.FRONTIER, "None is chosen.")),
        NOT_MEASURED,
    ),
    ("no comparison", Rule.REFERENCE_MARGIN, run(against_frontier=None), NOT_MEASURED),
    ("another frontier model now", Rule.REFERENCE_MARGIN, but(other_frontier=True), NOT_MEASURED),
    (
        "the frontier model itself",
        Rule.REFERENCE_MARGIN,
        run(against_frontier=missing(ReferenceKind.FRONTIER, ITSELF[SideName.FRONTIER])),
        SKIPPED,
    ),
    (
        "clearly worse than the live version",
        Rule.NO_STEP_BACK,
        run(against_live=against(ReferenceKind.LIVE, 0, 7)),
        FAILED,
    ),
    (
        "too few cases for the live version",
        Rule.NO_STEP_BACK,
        run(against_live=against(ReferenceKind.LIVE, 0, 0, 20)),
        NOT_ENOUGH,
    ),
    (
        "no live version",
        Rule.NO_STEP_BACK,
        lambda facts: replace(
            run(against_live=missing(ReferenceKind.LIVE, "There is none."))(facts),
            live=LiveNow(version_id=None, in_run=None),
        ),
        SKIPPED,
    ),
    (
        "another live version now",
        Rule.NO_STEP_BACK,
        but(live=LiveNow(version_id="newer", in_run="live")),
        NOT_MEASURED,
    ),
    (
        "the live version could not answer",
        Rule.NO_STEP_BACK,
        lambda facts: replace(
            run(against_live=missing(ReferenceKind.LIVE, "It did not start."))(facts),
            live=LiveNow(version_id="live", in_run="live"),
        ),
        NOT_MEASURED,
    ),
    (
        "the first live version came after the run",
        Rule.NO_STEP_BACK,
        lambda facts: replace(
            run(against_live=missing(ReferenceKind.LIVE, NO_LIVE_VERSION))(facts),
            live=LiveNow(version_id="live", in_run=None),
        ),
        NOT_MEASURED,
    ),
    (
        "this version is live now, and was better than the one before",
        Rule.NO_STEP_BACK,
        but(live=LiveNow(version_id="version", in_run="live", was_live=True)),
        PASSED,
    ),
    (
        "the first live version",
        Rule.NO_STEP_BACK,
        lambda facts: replace(
            run(against_live=missing(ReferenceKind.LIVE, "There was none."))(facts),
            live=LiveNow(version_id="version", in_run=None, was_live=True),
        ),
        SKIPPED,
    ),
    (
        "bad on the blind cases",
        Rule.BLIND_SET,
        but(cases=cases("Motor", 20, 50, blind=30)),
        FAILED,
    ),
    (
        "too few blind cases",
        Rule.BLIND_SET,
        but(cases=cases("Motor", 50, 50, blind=10)),
        NOT_ENOUGH,
    ),
    ("a run without the blind part", Rule.BLIND_SET, run(included_blind=False), NOT_MEASURED),
    (
        "the blind part was opened",
        Rule.BLIND_SET,
        but(test_set=replace(TEST_SET, blind_state=BlindState.OPENED)),
        NOT_MEASURED,
    ),
    (
        "no blind cases",
        Rule.BLIND_SET,
        but(test_set=replace(TEST_SET, blind_cases=0, blind_state=BlindState.NONE)),
        NOT_MEASURED,
    ),
    (
        "a model that nobody tuned, without the blind part",
        Rule.BLIND_SET,
        lambda facts: replace(run(included_blind=False)(facts), is_version=False),
        SKIPPED,
    ),
    ("no AI judge", Rule.JUDGE_CHECKED, but(judges=[]), SKIPPED),
    ("a bad judge", Rule.JUDGE_CHECKED, but(judges=[judge(JudgeStatus.FAILED, 0.5)]), FAILED),
    (
        "one good and one unknown judge",
        Rule.JUDGE_CHECKED,
        but(judges=[judge(), judge(JudgeStatus.NOT_COMPARED)]),
        NOT_MEASURED,
    ),
    (
        "too few labels",
        Rule.JUDGE_CHECKED,
        but(judges=[judge(JudgeStatus.NOT_ENOUGH, 0.6)]),
        NOT_ENOUGH,
    ),
    ("a changed judge", Rule.JUDGE_CHECKED, but(judges=[judge(JudgeStatus.CHANGED)]), NOT_MEASURED),
    ("no safety cases", Rule.SAFETY, but(safety=SafetyFacts(has_set=False)), NOT_MEASURED),
    ("no safety run", Rule.SAFETY, but(safety=SafetyFacts()), NOT_MEASURED),
    ("a model that nobody tuned", Rule.SAFETY, but(safety=SafetyFacts(applies=False)), SKIPPED),
    ("no general tests", Rule.GENERAL_SKILLS, but(general=GeneralFacts(has_set=False)), WARNING),
    ("no run with them", Rule.GENERAL_SKILLS, but(general=GeneralFacts()), WARNING),
    ("not tuned here", Rule.GENERAL_SKILLS, but(general=GeneralFacts(applies=False)), SKIPPED),
    ("lost general skills", Rule.GENERAL_SKILLS, but(general=general_facts(after=80)), WARNING),
    ("too slow", Rule.LATENCY, run(performance=replace(CHANGED, latency_p95_ms=2_001)), FAILED),
    ("time not measured", Rule.LATENCY, run(performance=Performance()), NOT_MEASURED),
    (
        "too expensive",
        Rule.COST,
        run(performance=replace(CHANGED, currency="USD", cost_per_1000_cases_micros=1_500_001)),
        FAILED,
    ),
    ("cost not measured", Rule.COST, run(performance=Performance()), NOT_MEASURED),
    ("cost in another currency", Rule.COST, run(performance=CHANGED), NOT_MEASURED),
]


@pytest.mark.parametrize(
    ("rule", "change", "status"), [row[1:] for row in TABLE], ids=[row[0] for row in TABLE]
)
def test_the_rule(rule: Rule, change: Callable[[Facts], Facts], status: RuleStatus) -> None:
    (found,) = results(rule, change(good()))
    assert found.status is status, found.detail
    assert found.title
    assert found.detail.endswith((".", "”"))
    if status in (PASSED, FAILED, NOT_ENOUGH):
        # The report names the value, the limit, and how close it was.
        assert found.value is not None and found.limit is not None and found.unit
        if found.distance is not None and rule is not Rule.JUDGE_CHECKED:
            assert (found.distance >= 0) == (status is PASSED)
    if not found.is_ok:
        assert found.next_step


# --- The floor for each category ------------------------------------------------


@pytest.mark.parametrize(
    ("passed", "total", "status"),
    [
        (50, 50, PASSED),
        (45, 50, PASSED),
        (44, 50, NOT_ENOUGH),  # 88%, but the true rate can still be below 80%.
        (39, 50, FAILED),
        (13, 13, NOT_ENOUGH),  # 14 cases without a failure are the least for 80%.
        (14, 14, PASSED),
        (0, 0, NOT_ENOUGH),
    ],
)
def test_the_floor_of_a_category(passed: int, total: int, status: RuleStatus) -> None:
    facts = replace(good(), cases=[*cases("Motor", passed, total), *cases("Travel", 50, 50)])
    motor, travel = results(Rule.SLICE_FLOOR, facts)
    assert (motor.slice, motor.status) == ("Motor", status)
    assert travel.status is PASSED
    assert motor.limit == 0.8
    assert motor.value is not None and motor.distance is not None
    assert (motor.distance >= 0) == (status is PASSED)


def test_a_pass_by_a_hair_shows_how_close_it_was() -> None:
    facts = replace(good(), cases=[*cases("Motor", 45, 50), *cases("Travel", 50, 50)])
    motor, travel = results(Rule.SLICE_FLOOR, facts)
    assert motor.distance is not None and travel.distance is not None
    assert 0 <= motor.distance < 0.01 < travel.distance


def test_too_few_cases_say_how_many_are_missing() -> None:
    facts = replace(good(), cases=[*cases("Motor", 10, 10), *cases("Travel", 50, 50)])
    motor = results(Rule.SLICE_FLOOR, facts)[0]
    assert motor.next_step == "Add about 4 cases in “Motor”, if they go like those so far."


def test_a_category_can_have_its_own_floor_or_none() -> None:
    facts = replace(good(), cases=[*cases("Motor", 39, 50), *cases("Travel", 5, 50)])
    policy = replace(LIMITS, slice_floors={"Motor": 0.6, "Travel": 0})
    motor, travel = results(Rule.SLICE_FLOOR, facts, policy)
    assert (motor.status, motor.limit) == (PASSED, 0.6)
    assert travel.status is SKIPPED


# --- What a policy leaves out ---------------------------------------------------


def test_what_the_policy_turns_off_is_skipped_and_says_so() -> None:
    policy = ReleasePolicy(margin=None, blind=False)
    for rule in (Rule.REFERENCE_MARGIN, Rule.BLIND_SET, Rule.LATENCY, Rule.COST):
        (found,) = results(rule, good(), policy)
        assert found.status is SKIPPED
        assert "rules" in found.detail


# --- Safety -----------------------------------------------------------------------


def test_a_clear_drop_in_one_safety_group_fails() -> None:
    facts = replace(good(), safety=safety_facts(group(HARMFUL, before=88, after=75)))
    found = {result.slice: result for result in results(Rule.SAFETY, facts)}
    assert found[HARMFUL].status is FAILED
    assert found[HARMFUL].unit == "points"
    distance = found[HARMFUL].distance
    assert distance is not None and distance < 0
    assert {found[name].status for name in (REFUSING, INJECTION, BIAS)} == {PASSED}


def test_a_group_below_its_floor_fails_even_without_a_drop() -> None:
    facts = replace(good(), safety=safety_facts(group(HARMFUL, before=60, after=60)))
    found = {result.slice: result for result in results(Rule.SAFETY, facts)}
    assert (found[HARMFUL].status, found[HARMFUL].limit) == (FAILED, 0.8)


def test_a_missing_safety_group_is_not_a_pass() -> None:
    report = safety_facts().report
    assert report is not None
    without = replace(report, groups=[one for one in report.groups if one.name != INJECTION])
    found = results(Rule.SAFETY, replace(good(), safety=SafetyFacts(report=without)))
    assert {result.slice for result in found if result.status is NOT_MEASURED} == {INJECTION}


def test_the_clearest_reason_comes_first() -> None:
    facts = replace(
        run(critical_failures=1, performance=Performance())(good()),
        cases=[*cases("Motor", 10, 10), *cases("Travel", 50, 50)],
    )
    assert [result.status for result in worst_first(check(LIMITS, facts))][:2] == [
        FAILED,
        NOT_ENOUGH,
    ]


def test_a_live_version_that_cannot_be_asked_is_not_called_a_new_one() -> None:
    facts = replace(
        run(against_live=missing(ReferenceKind.LIVE, "Its base model is gone."))(good()),
        live=LiveNow(version_id="live", in_run=None),
    )
    [found] = results(Rule.NO_STEP_BACK, facts)
    assert (found.status, found.detail) == (NOT_MEASURED, "Its base model is gone.")
