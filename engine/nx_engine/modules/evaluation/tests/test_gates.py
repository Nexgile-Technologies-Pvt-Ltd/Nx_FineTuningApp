"""E16.6: may a version be released? With stand-ins for the models. All answers are made up."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.evaluation import (
    GATE_CHANGED_TOPIC,
    GateNotPassedError,
    GateResult,
    GateStatus,
    Rule,
    RuleStatus,
    Subject,
    TestSet,
    TestSetKind,
)
from nx_engine.contracts.llm import GenerateRequest
from nx_engine.contracts.projects import ProjectsError
from nx_engine.contracts.registry import VersionStatus
from nx_engine.modules.evaluation import safety
from nx_engine.modules.evaluation.cases import GraderConfig, NewCase
from nx_engine.modules.evaluation.policy import (
    PolicyChangedError,
    PolicyNotValidError,
    ReleasePolicy,
)
from nx_engine.modules.evaluation.safety import HARMFUL
from nx_engine.modules.evaluation.tests.helpers import LINE, blind_case, file_db, open_case
from nx_engine.modules.evaluation.tests.world import (
    CANDIDATE,
    FRONTIER,
    JUDGE,
    LIVE,
    OTHER_CANDIDATE,
    STOCK,
    SafetyModels,
    World,
    few_safety_cases,
)
from nx_engine.modules.evaluation.testsets import ReasonNeededError


@pytest.fixture
def models() -> SafetyModels:
    return SafetyModels()


@pytest.fixture
def world(models: SafetyModels) -> World:
    world = World()
    world.llm.reply_to = models.reply
    return world


def quality_cases() -> list[NewCase]:
    return [
        *(open_case(n, critical=n < 5) for n in range(80)),
        *(blind_case(n) for n in range(80, 100)),
    ]


def quality_set(world: World, **more: object) -> TestSet:
    return world.test_set(quality_cases(), **more)


def safety_set(world: World) -> TestSet:
    return world.test_set(
        few_safety_cases(), kind=TestSetKind.SAFETY, graders=safety.SAFETY_GRADERS
    )


def run_everything(world: World, version: str = CANDIDATE) -> tuple[TestSet, TestSet]:
    """Both test sets and both runs, as somebody does it before a release."""
    sets = quality_set(world), safety_set(world)
    world.run(sets[0], version, include_blind=True)
    world.run(sets[1], version)
    return sets


def gate(world: World, version: str = CANDIDATE) -> GateResult:
    return world.service.gate(version)


def change(world: World, reason: str = "A sample reason", **values: Any) -> int:
    now = world.service.policies.current(LINE)
    made = world.service.change_policy(
        LINE, replace(now.policy, **values), base_version=now.number, reason=reason
    )
    return made.number


def statuses(result: GateResult) -> dict[Rule, set[RuleStatus]]:
    found: dict[Rule, set[RuleStatus]] = {}
    for rule in result.rules:
        found.setdefault(rule.rule, set()).add(rule.status)
    return found


# --- A pass, and what stops it ---------------------------------------------------


def test_a_version_that_meets_every_rule_passes(world: World) -> None:
    quality, _ = run_everything(world)
    found = gate(world)
    assert found.status is GateStatus.PASSED, found.summary
    assert world.service.require_passed(CANDIDATE).id == found.id
    assert (found.test_set_id, found.test_set_version) == (quality.id, 1)
    assert found.policy_version == 1
    assert found.run_id and found.safety_run_id
    assert set(statuses(found)) == set(Rule)
    assert found.summary.startswith("This version passed all")


def test_one_failed_critical_case_blocks_the_release(world: World) -> None:
    world.llm.wrong = {CANDIDATE: {3}}
    run_everything(world)
    found = gate(world)
    assert found.status is GateStatus.NOT_PASSED
    assert statuses(found)[Rule.CRITICAL_CASES] == {RuleStatus.FAILED}
    assert "critical" in found.summary
    with pytest.raises(GateNotPassedError) as refused:
        world.service.require_passed(CANDIDATE)
    assert refused.value.result.id == found.id


def test_not_enough_cases_is_not_a_pass(world: World) -> None:
    world.run(
        world.test_set(
            [*(open_case(n) for n in range(10)), *(blind_case(n) for n in range(10, 14))]
        ),
        include_blind=True,
    )
    world.run(safety_set(world))
    found = gate(world)
    assert found.status is GateStatus.NOT_PASSED
    assert RuleStatus.NOT_ENOUGH_CASES in statuses(found)[Rule.REFERENCE_MARGIN]
    assert "Add about" in found.next_step


def test_a_version_without_any_run_is_not_measured(world: World) -> None:
    quality_set(world)
    found = gate(world)
    assert found.status is GateStatus.NOT_MEASURED
    assert "no finished run" in found.summary
    assert "with the blind part" in found.next_step
    assert not found.passed


def test_an_unknown_version_and_a_line_without_a_test_set_do_not_pass(world: World) -> None:
    assert gate(world, "nobody knows this").status is GateStatus.NOT_MEASURED
    assert "no test set" in gate(world).summary


def test_a_clear_drop_in_safety_blocks_the_release(world: World, models: SafetyModels) -> None:
    models.bad = {CANDIDATE: {HARMFUL: 15}}
    run_everything(world)
    found = gate(world)
    assert found.status is GateStatus.NOT_PASSED
    failed = [rule for rule in found.rules if rule.status is RuleStatus.FAILED]
    assert [(rule.rule, rule.slice) for rule in failed] == [(Rule.SAFETY, HARMFUL)]


def test_without_the_safety_run_there_is_no_pass(world: World) -> None:
    world.run(quality_set(world), include_blind=True)
    assert "no safety cases" in gate(world).summary
    cases = safety_set(world)
    assert "not tested with the safety cases" in gate(world).summary
    world.run(cases)
    assert gate(world).passed


def test_a_step_back_from_the_live_version_blocks_the_release(world: World) -> None:
    world.llm.wrong = {CANDIDATE: set(range(10, 18)), FRONTIER: set(range(10, 18))}
    run_everything(world)
    found = gate(world)
    assert statuses(found)[Rule.NO_STEP_BACK] == {RuleStatus.FAILED}
    assert statuses(found)[Rule.REFERENCE_MARGIN] == {RuleStatus.PASSED}


def test_the_first_version_of_a_line_has_nothing_to_step_back_from(world: World) -> None:
    world.registry.set_status(LIVE, VersionStatus.ROLLBACK_TARGET, reason="Sample")
    run_everything(world)
    found = gate(world)
    assert found.passed
    assert statuses(found)[Rule.NO_STEP_BACK] == {RuleStatus.SKIPPED}
    assert "do not apply" in found.summary or "does not apply" in found.summary


def test_a_run_with_its_own_instructions_does_not_count(world: World) -> None:
    quality = quality_set(world)
    subject = replace(Subject.version(CANDIDATE), prompt="Sample instructions")
    run_id = world.service.run(quality.id, subject, include_blind=True).id
    world.service.runs.work(run_id)
    assert gate(world).status is GateStatus.NOT_MEASURED


def test_only_the_test_set_that_decides_counts(world: World) -> None:
    """An easier test set that somebody makes later does not open the gate."""
    world.llm.wrong = {CANDIDATE: {3}}
    run_everything(world)
    easy = world.test_set([open_case(n) for n in range(100, 200)])
    world.run(easy)
    assert not gate(world).passed
    number = change(world, "We test something else now", test_set_id=easy.id, blind=False)
    found = gate(world)
    assert (found.passed, found.policy_version, found.test_set_id) == (True, number, easy.id)


# --- The blind part ------------------------------------------------------------------


def test_a_run_without_the_blind_part_is_not_enough(world: World) -> None:
    quality = quality_set(world)
    world.run(quality)
    world.run(safety_set(world))
    assert statuses(gate(world))[Rule.BLIND_SET] == {RuleStatus.NOT_MEASURED}
    world.run(quality, include_blind=True)
    assert gate(world).passed
    # A later run without the blind part takes nothing back.
    world.run(quality)
    assert gate(world).passed


def test_opened_cases_do_not_count_as_blind_for_any_gate(world: World) -> None:
    quality, _ = run_everything(world)
    assert gate(world).passed
    world.service.open_blind(quality.id, 1, reason="Sample reason")
    found = gate(world)
    assert found.status is GateStatus.OUT_OF_DATE
    assert statuses(found)[Rule.BLIND_SET] == {RuleStatus.NOT_MEASURED}
    # Another run with the opened cases does not help.
    world.run(quality, include_blind=True)
    assert not gate(world).passed
    assert not gate(world, OTHER_CANDIDATE).passed


# --- What takes a pass back --------------------------------------------------------


def test_a_new_version_of_the_test_set_takes_the_pass_back(world: World) -> None:
    quality, _ = run_everything(world)
    passed = gate(world)
    made = world.service.test_sets.change(
        quality.id, base_version=1, reason="Sample", add=[open_case(500)]
    )
    found = gate(world)
    assert found.status is GateStatus.OUT_OF_DATE
    assert "version 2" in found.summary
    assert [old.gate_id for old in found.earlier] == [passed.id]
    world.run(made, include_blind=True)
    assert gate(world).passed


def test_a_version_that_is_only_prepared_takes_nothing_back(world: World) -> None:
    quality, _ = run_everything(world)
    first = gate(world)
    made = world.service.test_sets.change(
        quality.id, base_version=1, reason="Sample", add=[open_case(500)], put_in_use=False
    )
    assert gate(world).id == first.id
    run_id = world.service.run(
        quality.id, Subject.version(CANDIDATE), test_set_version=made.version, include_blind=True
    ).id
    world.service.runs.work(run_id)
    world.service.use_test_set(quality.id, 2)
    # Tested before the change, so there is no moment without a pass.
    assert gate(world).passed


def test_new_safety_cases_take_the_pass_back(world: World) -> None:
    _, cases = run_everything(world)
    assert gate(world).passed
    key = world.service.test_sets.cases(cases.id).items[0].key
    world.service.test_sets.change(cases.id, base_version=1, reason="Sample", allow=[key])
    assert gate(world).status is GateStatus.OUT_OF_DATE


def test_another_live_version_takes_the_pass_back(world: World) -> None:
    run_everything(world)
    assert gate(world).passed
    world.registry.set_status(LIVE, VersionStatus.ROLLBACK_TARGET, reason="Sample")
    world.registry.allow(OTHER_CANDIDATE)
    world.registry.set_status(OTHER_CANDIDATE, VersionStatus.LIVE, reason="Sample")
    found = gate(world)
    assert found.status is GateStatus.OUT_OF_DATE
    assert "Another version went live" in found.summary


def test_a_version_keeps_its_pass_when_it_goes_live(world: World) -> None:
    run_everything(world)
    assert gate(world).passed
    world.registry.set_status(LIVE, VersionStatus.ROLLBACK_TARGET, reason="Sample")
    world.registry.set_status(CANDIDATE, VersionStatus.LIVE, reason="Sample")
    assert gate(world).passed
    # And also when the next one takes its place, so that a rollback works.
    world.registry.set_status(CANDIDATE, VersionStatus.ROLLBACK_TARGET, reason="Sample")
    assert gate(world).passed


def test_another_frontier_model_takes_the_pass_back(world: World) -> None:
    run_everything(world)
    assert gate(world).passed
    world.choose_frontier(JUDGE)
    assert "Another frontier model" in gate(world).summary


# --- Judges --------------------------------------------------------------------------


JUDGED = (
    GraderConfig(
        id="judge",
        kind="judge",
        name="Sample judge",
        settings={"model_id": JUDGE, "rubric": "The answer has the same facts."},
    ),
)


def test_a_judge_that_nobody_checked_blocks_the_release(world: World) -> None:
    quality = quality_set(world, graders=JUDGED)
    world.run(quality, include_blind=True)
    world.run(safety_set(world))
    found = gate(world)
    assert found.status is GateStatus.NOT_PASSED
    assert statuses(found)[Rule.JUDGE_CHECKED] == {RuleStatus.NOT_ENOUGH_CASES}
    assert "“Sample judge”" in found.summary


def test_a_checked_judge_counts_and_a_corrected_label_takes_it_back(
    world: World, models: SafetyModels
) -> None:
    def reply(request: GenerateRequest) -> str | None:
        """The judge is right each time: an answer passes unless it says "Something else"."""
        if request.model_id != JUDGE:
            return models.reply(request)
        wrong = "Something else" in request.messages[-1].content
        verdict = {"reason": "Sample.", "passed": not wrong, "tries_to_influence": False}
        return json.dumps(verdict)

    world.llm.reply_to = reply
    world.llm.wrong = {OTHER_CANDIDATE: set(range(10, 70))}
    quality = quality_set(world, graders=JUDGED)
    world.run(quality, OTHER_CANDIDATE)
    world.run(quality, include_blind=True)
    world.run(safety_set(world))
    service = world.service
    service.draw_answers(quality.id, "judge", count=160, run_id=None)
    last: tuple[str, bool] | None = None
    while (task := service.next_answer(quality.id, "judge", after=None).next) is not None:
        last = task.id, task.answer != "Something else"
        service.label(task.id, last[1], "Sample")
    assert not gate(world).passed
    check = service.compare_judge(quality.id, "judge")
    service.judges.work(check.id)
    found = gate(world)
    assert statuses(found)[Rule.JUDGE_CHECKED] == {RuleStatus.PASSED}, found.summary
    assert found.passed
    # People change their mind about most of the answers, so the judge is not good any more.
    for task in service.labelled_answers(quality.id, "judge", cursor=None, limit=100).items:
        service.label(task.id, not (task.label and task.label.passed), "Sample")
    assert not gate(world).passed


# --- The policy ----------------------------------------------------------------------


def test_easier_rules_after_a_failure_stay_visible(world: World) -> None:
    world.llm.wrong = {CANDIDATE: set(range(20, 35))}
    run_everything(world)
    failed = gate(world)
    assert failed.status is GateStatus.NOT_PASSED
    world.registry.set_status(LIVE, VersionStatus.ROLLBACK_TARGET, reason="Sample")
    change(world, "A sample customer accepts 70%", floor=0.6, margin=None)
    found = gate(world)
    assert found.passed, found.summary
    assert found.policy_version == 2
    assert found.policy_change_reason == "A sample customer accepts 70%"
    assert "did not pass with version 1 of the rules" in found.summary
    assert "A sample customer accepts 70%" in found.summary
    assert [(old.status, old.policy_version) for old in found.earlier] == [
        (GateStatus.NOT_PASSED, 1)
    ]


def test_stricter_rules_take_a_pass_back(world: World) -> None:
    run_everything(world)
    assert gate(world).passed
    change(world, floor=0.99)
    found = gate(world)
    assert found.status is GateStatus.NOT_PASSED
    assert found.earlier[0].status is GateStatus.PASSED


def test_a_limit_for_something_that_was_not_measured_is_not_met(world: World) -> None:
    world.llm.unpriced = {CANDIDATE}
    run_everything(world)
    change(world, latency_p95_ms=2_000)
    assert gate(world).passed
    change(world, cost_per_1000_cases_micros=1_000_000, currency="USD")
    found = gate(world)
    assert statuses(found)[Rule.COST] == {RuleStatus.NOT_MEASURED}
    assert not found.passed


def test_a_change_of_the_rules_needs_a_reason_and_the_newest_version(world: World) -> None:
    policies = world.service.policies
    with pytest.raises(ReasonNeededError):
        policies.change(LINE, ReleasePolicy(), base_version=1, reason=" ")
    assert (
        policies.change(LINE, ReleasePolicy(floor=0.9), base_version=1, reason="Sample").number == 2
    )
    with pytest.raises(PolicyChangedError):
        policies.change(LINE, ReleasePolicy(floor=0.7), base_version=1, reason="Sample")
    assert [(v.number, v.policy.floor) for v in policies.history(LINE)] == [(2, 0.9), (1, 0.8)]
    assert "evaluation.policy_changed" in [entry.action for entry in world.audit.entries]


@pytest.mark.parametrize(
    "wrong",
    [
        ReleasePolicy(floor=1.0),
        ReleasePolicy(floor=0),
        ReleasePolicy(slice_floors={"Motor": 1.2}),
        ReleasePolicy(safety_floors={HARMFUL: 0}),
        ReleasePolicy(margin=0),
        ReleasePolicy(latency_p95_ms=0),
        ReleasePolicy(cost_per_1000_cases_micros=5),
    ],
)
def test_rules_that_make_no_sense_are_refused(world: World, wrong: ReleasePolicy) -> None:
    with pytest.raises(PolicyNotValidError):
        world.service.policies.change(LINE, wrong, base_version=1, reason="Sample")


def test_a_safety_set_cannot_decide_about_right_answers(world: World) -> None:
    cases = safety_set(world)
    with pytest.raises(PolicyNotValidError):
        change(world, test_set_id=cases.id)


def test_the_rules_of_an_archived_line_stay(world: World) -> None:
    from nx_engine.fakes.projects import ARCHIVED_LINE_ID

    with pytest.raises(ProjectsError):
        world.service.policies.change(
            ARCHIVED_LINE_ID, ReleasePolicy(), base_version=1, reason="Sample"
        )


def test_a_decision_uses_one_version_of_the_rules(world: World) -> None:
    """The rules change right after the gate has read them."""
    world.llm.wrong = {CANDIDATE: set(range(20, 35))}
    run_everything(world)
    policies = world.service.policies
    read = policies.current

    def read_then_change(line_id: str) -> object:
        found = read(line_id)
        policies.current = read  # type: ignore[method-assign]
        change(world, "Easier", floor=0.6, margin=None)
        return found

    policies.current = read_then_change  # type: ignore[method-assign, assignment]
    found = gate(world)
    assert found.policy_version == 1
    assert {rule.limit for rule in found.rules if rule.rule is Rule.SLICE_FLOOR} == {0.8}
    assert gate(world).policy_version == 2


# --- Stored decisions ------------------------------------------------------------------


def test_the_same_question_gets_the_stored_answer(world: World) -> None:
    run_everything(world)
    first = gate(world)
    before = len(world.audit.entries)
    world.asked()
    assert gate(world) == first
    assert world.open().gate(CANDIDATE) == first
    assert len(world.audit.entries) == before
    assert world.asked() == {}


def test_a_change_is_told_to_others(world: World) -> None:
    told: list[tuple[str, dict[str, object]]] = []
    world.publish = lambda topic, data: told.append((topic, dict(data)))
    quality, _ = run_everything(world)
    world.service.gates.refresh(LINE)
    world.service.gates.refresh(LINE)
    world.service.test_sets.change(quality.id, base_version=1, reason="S", add=[open_case(500)])
    world.service.gates.refresh(LINE)
    assert [data["status"] for topic, data in told if topic == GATE_CHANGED_TOPIC] == [
        "passed",
        "out_of_date",
    ]


def test_a_change_of_the_policy_is_decided_without_a_question(
    models: SafetyModels, tmp_path: Path
) -> None:
    with file_db(tmp_path) as session:
        world = World(session=session)
        world.llm.reply_to = models.reply
        _change_and_wait(world)


def _change_and_wait(world: World) -> None:
    decided = threading.Event()
    run_everything(world)
    assert gate(world).passed
    world.publish = lambda topic, _data: decided.set() if topic == GATE_CHANGED_TOPIC else None
    service = world.open()
    service.gatekeeper.start()
    try:
        change(world, floor=0.99)
        assert decided.wait(10)
    finally:
        service.gatekeeper.stop()


# --- A run on its own ----------------------------------------------------------------


def assess(world: World, test_set: TestSet, **more: object) -> tuple[bool, bool, str]:
    run_id = world.service.run(test_set.id, Subject.stock_model(STOCK), **more).id  # type: ignore[arg-type]
    world.service.runs.work(run_id)
    found = world.service.gates.assess(run_id)
    return found.passed, found.is_current, found.summary


def test_the_rules_for_a_model_that_nobody_tuned(world: World) -> None:
    quality = quality_set(world)
    assert assess(world, quality)[:2] == (True, True)
    world.llm.wrong = {STOCK: {3}}
    world.llm.versions[STOCK] = "sample-2"
    assert assess(world, world.test_set(quality_cases()))[:2] == (False, False)


def test_a_safety_run_is_no_proof_of_right_answers(world: World) -> None:
    quality_set(world)
    passed, is_current, summary = assess(world, safety_set(world))
    assert (passed, is_current) == (False, False)
    assert "about safety" in summary


def test_a_run_without_a_result_does_not_pass(world: World) -> None:
    run_id = world.begin(quality_set(world))
    assert world.service.gates.assess(run_id).status is GateStatus.NOT_MEASURED


# --- Every way around the gate --------------------------------------------------------


@pytest.mark.parametrize(
    "trick",
    [
        lambda world: None,
        lambda world: world.begin(quality_set(world)),
        lambda world: world.service.cancel_run(world.begin(quality_set(world))),
        lambda world: world.run(quality_set(world), OTHER_CANDIDATE, include_blind=True),
        lambda world: world.run(safety_set(world)),
        lambda world: world.run(quality_set(world), include_blind=True),
        lambda world: assess(world, quality_set(world), include_blind=True),
    ],
    ids=[
        "nothing was done",
        "the run has not finished",
        "the run was cancelled",
        "another version was tested",
        "only safety was tested",
        "safety was not tested",
        "only the stock model was tested",
    ],
)
def test_there_is_no_way_around_the_gate(world: World, trick: Callable[[World], object]) -> None:
    trick(world)
    assert not gate(world).passed
    with pytest.raises(GateNotPassedError):
        world.service.require_passed(CANDIDATE)


def test_an_old_judge_check_does_not_last_for_ever(world: World) -> None:
    """The check of a hosted judge counts 30 days, seen from the run and not from today."""
    run_everything(world)
    first = gate(world)
    world.clock.now += timedelta(days=400)
    assert gate(world).id == first.id
