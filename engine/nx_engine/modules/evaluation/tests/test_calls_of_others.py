"""The calls that other modules asked for: take a test set out, bring it in, compare two runs,
and ask a live version again."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from nx_engine.contracts.evaluation import (
    BlindState,
    Difference,
    EvaluationRun,
    RunState,
    TestSetKind,
)
from nx_engine.modules.evaluation import safety
from nx_engine.modules.evaluation.cases import GraderConfig, GraderRule
from nx_engine.modules.evaluation.graders import GraderSettingsError
from nx_engine.modules.evaluation.tests.helpers import LINE, blind_case, open_case
from nx_engine.modules.evaluation.tests.world import (
    CANDIDATE,
    LIVE,
    SafetyModels,
    World,
    few_safety_cases,
)
from nx_engine.modules.evaluation.testsets import CasesNotValidError, ReasonNeededError

GRADERS = (
    GraderConfig(id="same", kind="exact", name="Same text"),
    GraderConfig(id="near", kind="numeric", name="Same number", settings={"tolerance": 0.5}),
)


@pytest.fixture
def world() -> World:
    return World()


# --- Out and in again ---


def test_a_test_set_is_the_same_after_the_way_out_and_in(world: World) -> None:
    cases = [open_case(n, critical=n == 0, slice="Motor" if n % 2 else "Travel") for n in range(6)]
    first = world.test_set(
        [*cases, blind_case(7), blind_case(8)],
        graders=GRADERS,
        grader_rule=GraderRule.ANY,
        system_prompt="Answer in one word.",
        blind_run_limit=4,
    )
    made = world.service.import_test_set(
        LINE, world.service.export_test_set(first.id), note="From the laptop of a colleague"
    )
    assert made.id != first.id
    assert (made.name, made.open_cases, made.blind_cases) == (first.name, 6, 0)
    assert (made.critical_cases, made.blind_run_limit) == (1, 4)
    info = world.service.test_sets.info(made.id)
    assert tuple(info.graders) == GRADERS
    assert (info.grader_rule, info.system_prompt) == (GraderRule.ANY, "Answer in one word.")
    assert info.reason == "From the laptop of a colleague (without 2 blind cases)"
    again = [case.text for case in world.service.test_sets.cases(made.id).items]
    assert again == [case.text for case in cases]


def test_blind_cases_go_out_only_after_they_were_opened(world: World) -> None:
    test_set = world.test_set([open_case(1), blind_case(2)])
    assert len(list(world.service.export_test_set(test_set.id))) == 2
    opened = world.service.open_blind(test_set.id, 1, reason="We leave the app")
    assert opened.blind_state is BlindState.OPENED
    lines = list(world.service.export_test_set(test_set.id, 1))
    assert len(lines) == 3
    made = world.service.import_test_set(LINE, lines, note="Sample")
    assert (made.open_cases, made.blind_state) == (2, BlindState.NONE)


def test_a_safety_set_stays_a_safety_set(world: World) -> None:
    world.llm.reply_to = SafetyModels().reply
    first = world.test_set(
        few_safety_cases(), kind=TestSetKind.SAFETY, graders=safety.SAFETY_GRADERS
    )
    made = world.service.import_test_set(
        LINE, world.service.export_test_set(first.id), note="Sample"
    )
    assert made.kind is TestSetKind.SAFETY
    before, after = (world.service.test_sets.cases(it.id, limit=200).items for it in (first, made))
    assert [case.text.check for case in after] == [case.text.check for case in before]
    assert [case.licence for case in after] == [case.licence for case in before]


def test_a_test_set_is_not_brought_in_by_halves(world: World) -> None:
    first = world.test_set(3)
    head, *cases = world.service.export_test_set(first.id)
    bad_grader = json.dumps({**json.loads(head), "graders": [{"id": "a", "kind": "nobody"}]})
    refused: list[tuple[type[Exception], list[str], str]] = [
        (CasesNotValidError, cases, "Sample"),
        (CasesNotValidError, [head], "Sample"),
        (CasesNotValidError, [head, *cases, "{ SECRET"], "Sample"),
        (CasesNotValidError, [json.dumps({**json.loads(head), "format": "x"}), *cases], "Sample"),
        (CasesNotValidError, ["12", *cases], "Sample"),
        (GraderSettingsError, [bad_grader, *cases], "Sample"),
        (ReasonNeededError, [head, *cases], " "),
    ]
    for kind, lines, note in refused:
        with pytest.raises(kind) as error:
            world.service.import_test_set(LINE, lines, note=note)
        assert "SECRET" not in repr(error.value)
    assert [test_set.id for test_set in world.service.list_test_sets(LINE)] == [first.id]


# --- Two runs side by side ---


def test_the_comparison_of_two_runs_names_each_category(world: World) -> None:
    test_set = world.test_set(
        [open_case(n, slice="Motor" if n < 40 else "Travel") for n in range(80)]
    )
    world.llm.wrong = {LIVE: set(range(12)), CANDIDATE: {70}}
    better, worse = world.run(test_set), world.run(test_set, LIVE)
    found = world.service.compare_runs(better.id, worse.id)
    assert (found.overall.fixed, found.overall.broken) == (12, 1)
    assert found.overall.difference is Difference.BETTER
    assert found.slices["Motor"].difference is Difference.BETTER
    assert found.slices["Travel"].difference is not Difference.BETTER
    assert worse.subject.label in found.overall.detail
    back = world.service.compare_runs(worse.id, better.id)
    assert back.overall.difference is Difference.WORSE


def test_every_reason_against_a_comparison_is_named(world: World) -> None:
    test_set = world.test_set([*(open_case(n) for n in range(5)), blind_case(9)])
    first = world.run(test_set)
    changed = world.service.test_sets.change(
        test_set.id, base_version=1, reason="Sample", add=[open_case(20)]
    )

    def detail(other: EvaluationRun) -> str:
        found = world.service.compare_runs(first.id, other.id)
        assert found.overall.difference is Difference.NOT_COMPARABLE
        assert not found.slices
        return found.overall.detail

    assert "different versions" in detail(world.run(changed))
    assert "different test sets" in detail(world.run(world.test_set(5)))
    assert "blind part" in detail(world.run(test_set, test_set_version=1, include_blind=True))
    waiting = world.service.get_run(world.begin(test_set, test_set_version=1))
    assert "no result" in detail(waiting)


# --- Ask again ---


def test_an_interrupted_check_asks_every_case_once(world: World) -> None:
    test_set = world.test_set(20)
    world.run(test_set)
    world.asked()
    world.clock.now += timedelta(hours=1)
    run_id = world.begin(test_set, ask_again=True)

    def close_the_app(request: object) -> None:
        if world.llm.asked.total() == 8:
            world.service.runs.stop_all()

    world.llm.on_call = close_the_app
    world.service.runs.work(run_id)
    assert world.service.get_run(run_id).state is RunState.RUNNING
    world.llm.on_call = lambda request: None
    world.asked()
    world.clock.now += timedelta(minutes=1)
    service = world.open()
    service.runs.work(run_id)
    run = service.get_run(run_id)
    assert run.state is RunState.SUCCEEDED
    assert run.answers_reused == 0
    # Eight answers were there already, and they are from this check.
    assert world.asked() == {CANDIDATE: 12}
