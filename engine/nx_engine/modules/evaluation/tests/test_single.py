"""Grades for answers that belong to no test case. Every text and name is made up."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace

import pytest
from sqlalchemy import text

from nx_engine.contracts.catalogue import ModelKind
from nx_engine.contracts.evaluation import AnswerGrade, AnswersNotGradedError, AnswerToGrade
from nx_engine.contracts.llm import (
    BudgetRefusedError,
    CallContext,
    CancelToken,
    GenerateRequest,
    Purpose,
    ResultStatus,
)
from nx_engine.contracts.serving import EndpointState
from nx_engine.modules.evaluation.cases import GraderConfig, GraderRule
from nx_engine.modules.evaluation.models import Base
from nx_engine.modules.evaluation.tests.helpers import LINE
from nx_engine.modules.evaluation.tests.test_judges import CHECKER, Sample, answers
from nx_engine.modules.evaluation.tests.world import JUDGE, World

CONTEXT = CallContext(line_id=LINE, job_id="sample-probe")
RIGHT = "Sample: two weeks"
SAME = GraderConfig(id="same", kind="exact", name="Same text")


def to_grade(*said: str) -> list[AnswerToGrade]:
    return [AnswerToGrade(question="Sample: how long?", answer=it, reference=RIGHT) for it in said]


class Judged:
    """A test set whose judge passed its check, and takes "2 weeks" for "two weeks"."""

    def __init__(self, *graders: GraderConfig) -> None:
        self.sample = Sample(answers(), *graders)
        self.sample.all()
        self.world = self.sample.world
        self.world.llm.reply_to = self._reply
        self.world.llm.calls.clear()

    def _reply(self, request: GenerateRequest) -> str:
        data = json.loads(request.messages[-1].content)
        good = data["answer"].replace("2", "two") == data["right_answer"]
        return json.dumps({"reason": "Sample.", "tries_to_influence": False, "passed": good})

    def grade(self, *said: str, **more: object) -> Sequence[AnswerGrade]:
        return self.world.service.grade_answers(
            self.sample.test_set.id,
            to_grade(*said),
            context=CONTEXT,
            **more,  # type: ignore[arg-type]
        )

    @property
    def models(self) -> Sequence[str]:
        return self.world.service.judge_models(self.sample.test_set.id)


@pytest.fixture
def judged() -> Judged:
    return Judged()


def test_the_judge_decides_and_its_licence_is_checked_for_the_purpose(judged: Judged) -> None:
    assert judged.models == (JUDGE,)
    grades = judged.grade("Sample: 2 weeks", "Sample: ten weeks", purpose=Purpose.JUDGE_SHAPING)
    assert [one.passed for one in grades] == [True, False]
    calls = judged.world.llm.calls
    assert {call.purpose for call in calls} == {Purpose.JUDGE_SHAPING}
    assert {call.request.context for call in calls} == {CONTEXT}


def test_the_rule_of_the_test_set_joins_the_graders() -> None:
    for rule, expected in ((GraderRule.ALL, False), (GraderRule.ANY, True)):
        judged = Judged()
        made = judged.world.service.test_sets.change(
            judged.sample.test_set.id,
            base_version=1,
            reason="Sample",
            graders=[CHECKER, SAME],
            grader_rule=rule,
            put_in_use=True,
        )
        assert judged.grade("Sample: 2 weeks", version=made.version)[0].passed is expected


def test_an_old_version_grades_with_its_own_graders(judged: Judged) -> None:
    judged.world.service.test_sets.change(
        judged.sample.test_set.id,
        base_version=1,
        reason="Sample",
        graders=[SAME],
        put_in_use=True,
    )
    assert judged.grade("Sample: 2 weeks")[0].passed is False
    assert judged.world.llm.calls == []
    assert judged.grade("Sample: 2 weeks", version=1)[0].passed is True


def test_one_answer_without_a_result_does_not_stop_the_others(judged: Judged) -> None:
    judged.world.llm.next_results(ResultStatus.COMPLETE, ResultStatus.INVALID)
    grades = judged.grade(RIGHT, RIGHT, RIGHT)
    assert sorted(str(one.passed) for one in grades) == ["None", "True", "True"]
    assert "did not give a result" in next(it.reason for it in grades if it.passed is None)


# --- When nothing can be graded ---------------------------------------------


def test_a_judge_that_nobody_checked_does_not_count() -> None:
    sample = Sample(answers())
    service, test_set_id = sample.service, sample.test_set.id
    for ask in (
        lambda: service.judge_models(test_set_id),
        lambda: service.grade_answers(test_set_id, to_grade(RIGHT)),
    ):
        with pytest.raises(AnswersNotGradedError) as stopped:
            ask()
        assert "The judge “Sample judge” does not count yet." in stopped.value.detail
        assert stopped.value.next_step
    assert sample.world.llm.calls == []


@pytest.mark.parametrize(
    ("kind", "words"),
    [
        ("human", "a person decides about each answer"),
        ("citation", "a single answer has none"),
    ],
)
def test_graders_that_need_more_than_an_answer(kind: str, words: str) -> None:
    world = World()
    made = world.test_set(3, graders=[SAME, GraderConfig(id="more", kind=kind, name="Sample")])
    with pytest.raises(AnswersNotGradedError, match=words):
        world.service.judge_models(made.id)
    with pytest.raises(AnswersNotGradedError, match=words):
        world.service.grade_answers(made.id, to_grade(RIGHT))


def test_a_judge_that_is_silent_or_refused_stops_after_one_answer(judged: Judged) -> None:
    judged.world.llm.next_results(ResultStatus.ERROR)
    with pytest.raises(AnswersNotGradedError, match="The judge does not answer"):
        judged.grade(*[RIGHT] * 20)
    assert len(judged.world.llm.calls) == 1

    def refuse(_request: GenerateRequest) -> str:
        raise BudgetRefusedError("Sample: the budget is used up.", "Sample: ask for more.")

    judged.world.llm.calls.clear()
    judged.world.llm.reply_to = refuse
    with pytest.raises(AnswersNotGradedError, match="the budget is used up"):
        judged.grade(*[RIGHT] * 20)
    assert len(judged.world.llm.calls) <= 1


def test_another_version_of_the_judge_does_not_count(judged: Judged) -> None:
    judged.world.llm.versions[JUDGE] = "sample-2"
    with pytest.raises(AnswersNotGradedError, match="nobody has compared that one") as stopped:
        judged.grade(*[RIGHT] * 20)
    assert stopped.value.next_step == "Compare the judge again. The labels stay."
    assert len(judged.world.llm.calls) == 1


def test_a_cancel_keeps_the_grades_that_are_there(judged: Judged) -> None:
    stop = CancelToken()
    say = judged.world.llm.reply_to

    def reply(request: GenerateRequest) -> str | None:
        if len(judged.world.llm.calls) >= 3:
            stop.cancel()
        assert say is not None
        return say(request)

    judged.world.llm.reply_to = reply
    grades = judged.grade(*[RIGHT] * 60, cancel=stop)
    assert len(grades) == 60
    assert grades[0].passed is True
    assert grades[-1].passed is None
    assert len(judged.world.llm.calls) < 30


def stored(world: World) -> str:
    with world.session() as db:
        return str([db.execute(text(f'SELECT * FROM "{t}"')).all() for t in Base.metadata.tables])


def test_nothing_is_stored(judged: Judged) -> None:
    before = stored(judged.world)
    judged.grade(RIGHT)
    assert stored(judged.world) == before


def test_a_judge_on_this_computer_is_started_and_stopped_again(
    judged: Judged, monkeypatch: pytest.MonkeyPatch
) -> None:
    judged.world.serving.servers.clear()
    entry = judged.world.catalogue.get_model(JUDGE)
    monkeypatch.setattr(
        judged.world.catalogue,
        "get_model",
        lambda _model_id: replace(entry, kind=ModelKind.OPEN_WEIGHTS),
    )
    assert judged.grade(RIGHT)[0].passed is True
    states = [it.state for it in judged.world.serving.servers.values()]
    assert states == [EndpointState.STOPPED]
