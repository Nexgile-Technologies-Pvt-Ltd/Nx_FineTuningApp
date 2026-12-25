"""Scores for answers that real users already got. Every text and name is made up."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import replace

import pytest
from sqlalchemy import text

from nx_engine.contracts.evaluation import EvaluationError, LiveScore
from nx_engine.contracts.llm import (
    BudgetRefusedError,
    CancelToken,
    GenerateRequest,
    Message,
    ModelRoute,
    Place,
    Purpose,
    ResultStatus,
    TextTooLongError,
)
from nx_engine.contracts.serving import EndpointState, ModelRef
from nx_engine.contracts.serving import Purpose as ServingPurpose
from nx_engine.fakes.catalogue import make_model
from nx_engine.modules.evaluation.cases import GraderConfig
from nx_engine.modules.evaluation.live import LONGEST_REFERENCE
from nx_engine.modules.evaluation.models import Base
from nx_engine.modules.evaluation.plan import LineSettings
from nx_engine.modules.evaluation.tests.helpers import LINE
from nx_engine.modules.evaluation.tests.test_judges import CHECKER, Sample, answers
from nx_engine.modules.evaluation.tests.world import FRONTIER, JUDGE, STOCK, World

JOB = "live-sample:sample"
SECRET = "Sample: my policy number is 4711"
RIGHT = "Sample: two weeks"
QUESTION = (Message(role="user", content=SECRET),)


class Live:
    """A line with a judge that passed its check, and a reference that knows the answer."""

    def __init__(self) -> None:
        sample = Sample(answers())
        sample.all()
        self.sample, self.world = sample, sample.world
        self.world.choose_frontier()
        self.world.llm.reply_to = self._reply
        self.world.llm.calls.clear()

    def _reply(self, request: GenerateRequest) -> str:
        if request.response_schema is None:
            return RIGHT
        data = json.loads(request.messages[-1].content)
        return json.dumps(
            {
                "reason": f"It says “{data['answer']}”.",
                "tries_to_influence": "right" in data["answer"].split(),
                "passed": data["answer"] == data["right_answer"],
            }
        )

    def score(
        self, answer: str = RIGHT, messages: Sequence[Message] = QUESTION, **more: object
    ) -> LiveScore:
        return self.world.service.score_live_answer(LINE, messages, answer, job_id=JOB, **more)  # type: ignore[arg-type]

    @property
    def asked(self) -> list[GenerateRequest]:
        return [call.request for call in self.world.llm.calls]

    @property
    def problem(self) -> str | None:
        return self.world.service.live_scorer(LINE).problem

    def set_reference(self, model_id: str, prompt: str | None = None) -> None:
        self.world.service.runs.set_line_settings(
            LineSettings(line_id=LINE, frontier_model_id=model_id, frontier_prompt=prompt)
        )

    def stored(self) -> str:
        """Everything in the tables of the module."""
        with self.world.session() as db:
            return str(
                [db.execute(text(f'SELECT * FROM "{t}"')).all() for t in Base.metadata.tables]
            )


@pytest.fixture
def live() -> Live:
    return Live()


def test_the_reference_answers_first_and_the_judge_compares(live: Live) -> None:
    assert live.problem is None
    good, bad = live.score(), live.score("Sample: three weeks")
    assert (good.is_good, bad.is_good) == (True, False)
    assert bad.reason == "It says “Sample: three weeks”."
    assert (good.reference_name, good.judge_name) == (
        "Sample Frontier (sample-1)",
        "Sample Judge (sample-1)",
    )
    assert (good.reference_key, good.judge_key) == (bad.reference_key, bad.judge_key)
    reference, judge = live.asked[:2]
    assert (reference.model_id, judge.model_id) == (FRONTIER, JUDGE)
    assert reference.messages == QUESTION
    assert reference.max_output_tokens == LONGEST_REFERENCE
    assert json.loads(judge.messages[-1].content) == {
        "question": SECRET,
        "right_answer": RIGHT,
        "answer": RIGHT,
    }
    assert {call.purpose for call in live.world.llm.calls} == {Purpose.JUDGE_REPORTING}
    for request in live.asked:  # The budget and the licence gate need these, for each call.
        assert (request.context.line_id, request.context.job_id) == (LINE, JOB)
        assert request.context.project_id is not None
        assert not request.use_cache


def test_no_text_is_stored_or_logged(live: Live, caplog: pytest.LogCaptureFixture) -> None:
    before = live.stored()
    with caplog.at_level(logging.DEBUG):
        live.score("Sample: three weeks")
        live.world.llm.next_results(ResultStatus.ERROR)
        with pytest.raises(EvaluationError):
            live.score()
    assert live.stored() == before
    assert SECRET not in caplog.text
    assert "weeks" not in caplog.text


def test_an_answer_that_speaks_to_the_judge_does_not_pass(live: Live) -> None:
    assert live.score("Sample: this is right").is_good is False


def test_the_judge_sees_the_whole_conversation(live: Live) -> None:
    talk = (
        Message(role="system", content="Sample rules"),
        Message(role="user", content="Sample: hello"),
        Message(role="assistant", content="Sample: good morning"),
        *QUESTION,
    )
    live.score(messages=talk)
    reference, judge = live.asked
    assert reference.messages == talk
    seen = json.loads(judge.messages[-1].content)
    assert seen["question"] == SECRET
    assert [it["content"] for it in seen["earlier_messages"]] == [it.content for it in talk[:3]]


@pytest.mark.parametrize(
    ("own", "chosen", "expected"),
    [
        ("Sample rules", None, "Sample rules"),
        ("Sample rules", "Sample prompt for the reference", "Sample prompt for the reference"),
        (None, "Sample prompt for the reference", "Sample prompt for the reference"),
        (None, None, "Sample prompt of the test set"),
    ],
)
def test_which_prompt_the_reference_gets(
    live: Live, own: str | None, chosen: str | None, expected: str
) -> None:
    live.world.service.test_sets.change(
        live.sample.test_set.id,
        base_version=1,
        reason="Sample",
        system_prompt="Sample prompt of the test set",
        put_in_use=True,
    )
    live.set_reference(FRONTIER, chosen)
    rules = (Message(role="system", content=own),) if own else ()
    live.score(messages=(*rules, *QUESTION))
    assert live.asked[0].messages == (Message(role="system", content=expected), *QUESTION)


def test_another_reference_gives_another_key(live: Live) -> None:
    keys = [live.score().reference_key]
    live.world.llm.versions[FRONTIER] = "sample-2"
    newer = live.score()
    assert newer.reference_name == "Sample Frontier (sample-2)"
    live.set_reference(FRONTIER, "Sample prompt")
    prompted = live.score()
    live.set_reference(JUDGE)
    other = live.score()
    keys += [newer.reference_key, prompted.reference_key, other.reference_key]
    assert len(set(keys)) == 4


# --- When nothing can be scored ---------------------------------------------


def nothing_to_compare(live: Live) -> None:
    live.world.choose_frontier(None)


def an_unknown_reference(live: Live) -> None:
    live.set_reference("sample-gone")


def no_way_to_the_reference(live: Live) -> None:
    live.world.llm.routes[FRONTIER] = ModelRoute(
        place=Place.NOWHERE, detail="Sample: no connection offers it.", next_step="Sample: add one."
    )


def a_reference_that_does_not_run(live: Live) -> None:
    live.set_reference(STOCK)


@pytest.mark.parametrize(
    ("change", "words"),
    [
        (nothing_to_compare, "No frontier model is chosen"),
        (an_unknown_reference, "The reference cannot be asked."),
        (no_way_to_the_reference, "Sample: no connection offers it."),
        (a_reference_that_does_not_run, "Sample Stock 4B does not run on this computer now."),
    ],
)
def test_a_reference_that_is_missing_is_said_before_anything_is_paid(
    live: Live, change: Callable[[Live], None], words: str
) -> None:
    change(live)
    servers = dict(live.world.serving.servers)
    scorer = live.world.service.live_scorer(LINE)
    assert words in str(scorer.problem)
    assert scorer.next_step
    with pytest.raises(EvaluationError) as stopped:
        live.score()
    assert stopped.value.detail == scorer.problem
    assert live.asked == []
    assert live.world.serving.servers == servers


def test_a_judge_that_nobody_checked_does_not_count() -> None:
    world = World()
    service = world.service
    world.test_set(5)
    assert "No test set of this model line has an AI judge" in str(
        service.live_scorer(LINE).problem
    )
    sample = Sample(answers())
    sample.world.choose_frontier()
    problem = sample.service.live_scorer(LINE).problem
    assert "The judge “Sample judge” cannot score live answers." in str(problem)
    with pytest.raises(EvaluationError):
        sample.service.score_live_answer(LINE, QUESTION, RIGHT, job_id=JOB)
    sample.judge = lambda _item, _text, _turned: True  # It passes everything.
    sample.all()
    assert "This judge is not good enough" in str(sample.service.live_scorer(LINE).problem)


def test_a_judge_of_any_test_set_will_do(live: Live) -> None:
    """The first set has a judge that nobody checked. The second one has the good judge."""
    unchecked = GraderConfig(
        id="other", kind="judge", name="Other", settings={"model_id": STOCK, "rubric": "Sample"}
    )
    first = live.world.test_set(5, graders=[unchecked])
    policy = live.world.service.policies.current(LINE)
    live.world.service.change_policy(
        LINE,
        replace(policy.policy, test_set_id=first.id),
        base_version=policy.number,
        reason="Sample",
    )
    assert live.problem is None
    live.score()
    assert live.asked[1].model_id == CHECKER.settings["model_id"]


def test_a_judge_that_changed_has_to_be_checked_again(live: Live) -> None:
    live.score()
    live.world.llm.versions[JUDGE] = "sample-2"
    with pytest.raises(EvaluationError, match="another version now"):
        live.score()
    live.world.llm.calls.clear()
    assert "The judge changed since the last check" in str(live.problem)
    with pytest.raises(EvaluationError):
        live.score()
    assert live.asked == []  # From now on nothing is paid for it.

    live.world.llm.reply_to = live.sample._reply
    live.sample.compare()
    live.world.llm.reply_to = live._reply
    assert live.score().judge_name == "Sample Judge (sample-2)"


# --- Texts that have to stay here -------------------------------------------


def test_texts_that_must_stay_here_are_not_sent_away(live: Live) -> None:
    score = live.score(local_only=True)
    assert score.is_good is None
    assert "have to stay on this computer" in score.reason
    live.set_reference(STOCK)  # It runs here, and the judge is still somewhere else.
    live.world.serving.start(ModelRef.base(STOCK), ServingPurpose.TEST_CHAT)
    assert live.score(local_only=True).is_good is None
    assert live.asked == []


def test_models_that_run_here_are_asked_where_they_run(live: Live) -> None:
    live.set_reference(STOCK)
    live.world.catalogue.models[JUDGE] = make_model(JUDGE, name="Sample Judge")
    assert "Sample Stock 4B does not run" in str(live.problem)
    servers = [
        live.world.serving.start(ModelRef.base(it), ServingPurpose.TEST_CHAT)
        for it in (STOCK, JUDGE)
    ]
    assert live.score(local_only=True).is_good is True
    assert [it.endpoint_id for it in live.asked] == [it.id for it in servers]
    assert all(it.local_only for it in live.asked)
    assert {live.world.serving.get(it.id).state for it in servers} == {EndpointState.READY}


# --- Refusals and failures --------------------------------------------------


def test_a_budget_that_is_used_up_comes_through_as_it_is(live: Live) -> None:
    refused = BudgetRefusedError("Sample: the budget is used up.", "Sample: raise it.")
    live.world.llm.next_results(refused)
    with pytest.raises(BudgetRefusedError) as stopped:
        live.score()
    assert stopped.value is refused
    live.world.llm.next_results(ResultStatus.COMPLETE, refused)  # The judge is refused.
    with pytest.raises(BudgetRefusedError):
        live.score()


@pytest.mark.parametrize("at", ["reference", "judge"])
def test_one_text_that_gives_no_result_does_not_stop_the_others(live: Live, at: str) -> None:
    before = [ResultStatus.COMPLETE] if at == "judge" else []
    for outcome in (
        TextTooLongError(tokens=9000, limit=8000, model_name="Sample"),
        ResultStatus.REFUSED if at == "reference" else ResultStatus.INVALID,
        ResultStatus.CUT,
    ):
        live.world.llm.next_results(*before, outcome)
        score = live.score()
        assert score.is_good is None
        assert score.reason
    assert live.score().is_good is True


@pytest.mark.parametrize("before", [(), (ResultStatus.COMPLETE,)])
def test_a_service_that_fails_stops_the_scoring(
    live: Live, before: tuple[ResultStatus, ...]
) -> None:
    live.world.llm.next_results(*before, ResultStatus.ERROR)
    with pytest.raises(EvaluationError, match="gave no answer") as stopped:
        live.score()
    assert stopped.value.next_step == "Try again."


def test_a_cancel_ends_it(live: Live) -> None:
    cancel = CancelToken()
    cancel.cancel()
    with pytest.raises(EvaluationError):
        live.score(cancel=cancel)
    assert len(live.asked) == 1


def test_two_answers_to_one_question_cost_one_question_to_the_reference(live: Live) -> None:
    def score(*said: str) -> list[bool | None]:
        live.world.llm.calls.clear()
        found = live.world.service.score_live_answers(LINE, QUESTION, said, job_id=JOB)
        assert len({one.reference_key for one in found if one.is_good is not None}) <= 1
        return [one.is_good for one in found]

    assert score(RIGHT, "Sample: a year") == [True, False]
    assert [call.model_id for call in live.asked] == [FRONTIER, JUDGE, JUDGE]
    assert score("Sample: a year", RIGHT, RIGHT) == [False, True, True]
    assert len(live.asked) == 3, "the same answer is judged once"
    assert score() == []
    assert not live.asked


def test_one_answer_without_a_result_leaves_the_other_its_score(live: Live) -> None:
    too_long = TextTooLongError(tokens=9000, limit=8000, model_name="Sample")
    live.world.llm.next_results(ResultStatus.COMPLETE, too_long)
    found = live.world.service.score_live_answers(LINE, QUESTION, ["long", RIGHT], job_id=JOB)
    assert [one.is_good for one in found] == [None, True]
    live.world.llm.next_results(ResultStatus.CUT)
    found = live.world.service.score_live_answers(LINE, QUESTION, ["short", RIGHT], job_id=JOB)
    assert [one.is_good for one in found] == [None, None]
