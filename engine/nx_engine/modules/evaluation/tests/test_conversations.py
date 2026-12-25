"""A conversation of an agent is for training or for testing, and never for both (TRC-6).
All questions are made up."""

from __future__ import annotations

import json

import pytest

from nx_engine.contracts.evaluation import CaseChange as SourcedChange
from nx_engine.contracts.evaluation import CasePassage
from nx_engine.contracts.traces import CaseSide, Traces
from nx_engine.core.registry import ModuleNotAvailableError
from nx_engine.modules.evaluation.cases import CaseText, GraderRule, NewCase, Turn
from nx_engine.modules.evaluation.conversations import UsedForTrainingError
from nx_engine.modules.evaluation.tests.helpers import LINE, open_case
from nx_engine.modules.evaluation.tests.world import World
from nx_engine.modules.evaluation.testsets import CaseChange

LEARNED = "SAMPLE: Which papers does a storm claim need?"
"""The first question of the sample conversation 1."""


@pytest.fixture
def world() -> World:
    world = World()
    world.traces.use_for(["sample-trace-1"], CaseSide.TRAINING, used_by="Sample questions")
    return world


def case(question: str, *earlier: Turn) -> NewCase:
    return NewCase(text=CaseText(question=question, reference="Sample", history=earlier))


def create(world: World, *cases: NewCase) -> None:
    world.service.create_test_set(
        line_id=LINE,
        name="Sample",
        cases=cases,
        graders=None,
        grader_rule=GraderRule.ALL,
        system_prompt=None,
        blind_run_limit=10,
    )


def test_a_typed_case_that_a_model_may_have_learned_is_refused(world: World) -> None:
    with pytest.raises(UsedForTrainingError) as refused:
        create(world, open_case(1), case(LEARNED), open_case(2))
    assert "1 of these 3 cases" in refused.value.detail
    assert refused.value.problems == ("Case 2.",)
    assert "storm" not in refused.value.detail
    assert world.service.test_sets.for_line(LINE) == []
    create(world, open_case(1), open_case(2))


def test_the_whole_conversation_counts_and_not_only_the_last_question(world: World) -> None:
    later = case(
        "And how long does it take?",
        Turn(role="system", content="You help."),
        Turn(role="user", content=LEARNED),
        Turn(role="assistant", content="The claim form."),
    )
    with pytest.raises(UsedForTrainingError, match="This case asks"):
        create(world, later)
    create(world, case("And how long does it take?"))


def test_a_conversation_for_testing_may_become_a_case(world: World) -> None:
    world.traces.use_for(["sample-trace-5"], CaseSide.TESTING, used_by="Sample")
    create(world, case("SAMPLE: Is hail damage to a car covered?"))


def test_a_line_of_a_file_is_a_problem_like_others(world: World) -> None:
    content = f"question,answer\nSample one?,1\n{LEARNED},Papers\nSample two?,2\n".encode()
    found = world.service.read_file("cases.csv", content, LINE)
    assert [it.text.question for it in found.cases] == ["Sample one?", "Sample two?"]
    [problem] = found.problems
    assert problem.startswith("Line 3: it asks nearly the same as a conversation")
    assert found.without_category == 2
    # Without a model line nobody knows the project, so nothing can be compared.
    assert len(world.service.read_file("cases.csv", content, None).cases) == 3


def test_a_change_is_refused_only_for_a_new_question(world: World) -> None:
    test_set = world.test_set([case(LEARNED), open_case(1)])  # It was there before the training.
    [first, second] = world.service.test_sets.cases(test_set.id).items

    def change(key: str, question: str, version: int) -> None:
        changed = NewCase(text=CaseText(question=question, reference="Another answer"))
        world.service.change_test_set(
            test_set.id,
            base_version=version,
            reason="Sample",
            add=[],
            update=[CaseChange(key=key, case=changed)],
            remove=[],
            allow=[],
            drop_blind=False,
            graders=None,
            grader_rule=None,
            system_prompt=...,
            put_in_use=True,
        )

    change(first.key, LEARNED, 1)  # The same question with a corrected answer.
    with pytest.raises(UsedForTrainingError):
        change(second.key, LEARNED, 2)
    assert world.service.test_sets.get(test_set.id).version == 2


def test_a_decision_about_a_changed_document_is_checked_too(world: World) -> None:
    test_set = world.test_set([open_case(1)])
    new = SourcedChange(
        question=LEARNED,
        reference="Sample",
        passages=(CasePassage(document_id="doc-1", text="Sample passage"),),
    )
    with pytest.raises(UsedForTrainingError):
        world.service.change_cases(test_set.id, [new], reason="The document changed")
    assert world.service.test_sets.get(test_set.id).version == 1


def test_a_test_set_from_another_workspace_comes_without_these_cases(world: World) -> None:
    first = world.test_set([case(LEARNED), open_case(1), open_case(2, blind=True)])
    lines = list(world.service.export_test_set(first.id))
    made = world.service.import_test_set(LINE, lines, note="From a colleague")
    assert (made.open_cases, made.blind_cases) == (1, 0)
    assert world.service.test_sets.info(made.id).reason == (
        "From a colleague (without 1 blind case and 1 case that this project uses for training)"
    )
    only = [line for line in lines if json.loads(line).get("question") in (None, LEARNED)]
    with pytest.raises(UsedForTrainingError, match="no case left"):
        world.service.import_test_set(LINE, only, note="From a colleague")


def test_the_public_sets_are_not_compared(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[int] = []
    monkeypatch.setattr(world.traces, "sides_like", lambda _project, said: asked.append(len(said)))
    world.service.add_safety_set(LINE)
    assert asked == []


def test_evaluation_works_while_traces_is_off(world: World) -> None:
    def off() -> Traces:
        raise ModuleNotAvailableError("traces")

    world.service.conversations._find = off
    create(world, case(LEARNED))
