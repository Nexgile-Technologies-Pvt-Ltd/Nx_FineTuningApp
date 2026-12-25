"""Runs against three references (E16.3). Every other module is a stand-in."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select

from nx_engine.contracts.evaluation import (
    AnswerSettings,
    BlindLimitReachedError,
    Difference,
    EvaluationRun,
    ReferenceResult,
    RunState,
    Subject,
    SubjectNotUsableError,
    TestSet,
)
from nx_engine.contracts.llm import (
    BudgetRefusedError,
    EgressRefusedError,
    GenerateRequest,
    ModelNotReadyError,
    ModelRoute,
    Place,
    ResultStatus,
    TextTooLongError,
)
from nx_engine.contracts.projects import Outcome
from nx_engine.contracts.registry import ScoreAgainst
from nx_engine.contracts.serving import ModelRef
from nx_engine.contracts.serving import Purpose as ServingPurpose
from nx_engine.fakes.registry import DAMAGED_VERSION_ID
from nx_engine.modules.evaluation.cases import GraderConfig
from nx_engine.modules.evaluation.models import AnswerRow, GradeRow
from nx_engine.modules.evaluation.runner import BATCH, TRIES
from nx_engine.modules.evaluation.tests.helpers import MARKER, blind_case, file_db, open_case
from nx_engine.modules.evaluation.tests.world import (
    BASE,
    CANDIDATE,
    FRONTIER,
    JUDGE,
    LIVE,
    OTHER_CANDIDATE,
    STOCK,
    World,
    goes_to,
)
from nx_engine.modules.evaluation.testsets import CaseChange


@pytest.fixture
def world() -> Iterator[World]:
    made = World()
    yield made
    made.sandbox.close()


def frontier_of(run: EvaluationRun) -> ReferenceResult:
    assert run.against_frontier is not None
    return run.against_frontier


def live_of(run: EvaluationRun) -> ReferenceResult:
    assert run.against_live is not None
    return run.against_live


# --- The three results ----------------------------------------------------


def test_the_three_results_are_apart(world: World) -> None:
    world.llm.wrong = {CANDIDATE: {1, 2}, FRONTIER: {3}, LIVE: set(range(10))}
    run = world.run(world.test_set(40))
    assert run.state is RunState.SUCCEEDED
    assert run.score is not None
    assert (run.score.passed, run.score.cases, run.score.errors) == (38, 40, 0)
    frontier, live = frontier_of(run), live_of(run)
    assert frontier.reference_score is not None
    assert live.reference_score is not None
    assert (frontier.reference_score.passed, live.reference_score.passed) == (39, 30)
    assert frontier.comparison is not None
    assert (frontier.comparison.fixed, frontier.comparison.broken) == (1, 2)
    assert live.comparison is not None
    assert (live.comparison.fixed, live.comparison.broken) == (8, 0)
    assert live.comparison.difference is Difference.BETTER
    assert (frontier.label, live.label) == ("Sample Frontier", "v3")
    assert {part.name for part in run.slices} == {"Motor", "Travel"}
    assert all(part.against_frontier and part.against_live for part in run.slices)


def test_a_run_is_there_at_once_and_the_work_comes_later(world: World) -> None:
    test_set = world.test_set(40)
    run = world.service.run(test_set.id, Subject.version(CANDIDATE))
    assert run.state is RunState.QUEUED
    assert (run.cases_done, run.cases_total) == (0, 120)
    assert run.score is None
    assert not world.asked()


def test_no_live_version_yet(world: World) -> None:
    world.registry.live = lambda line_id: None  # type: ignore[method-assign]
    run = world.run(world.test_set(20))
    live = live_of(run)
    assert not live.available
    assert live.unavailable_reason == "There is no live version yet."
    assert live.comparison is None
    assert frontier_of(run).available
    assert run.score is not None
    assert run.score.passed == 20


def test_no_frontier_reference_is_chosen() -> None:
    world = World(frontier=False)
    run = world.run(world.test_set(5))
    assert frontier_of(run).unavailable_reason == (
        "No frontier reference is chosen for this model line."
    )
    assert live_of(run).available


def test_the_live_version_is_not_compared_with_itself(world: World) -> None:
    run = world.run(world.test_set(5), LIVE)
    assert live_of(run).unavailable_reason == "The tested version is the live one."
    assert world.asked() == {LIVE: 5, FRONTIER: 5}


@pytest.mark.parametrize("why", ["licence", "offline", "silent"])
def test_the_frontier_model_cannot_be_called(world: World, why: str) -> None:
    test_set = world.test_set(20)
    if why == "licence":
        world.catalogue.block(FRONTIER, "A sample rule blocks this model.")
    else:

        def refuse(request: GenerateRequest) -> None:
            if goes_to(request) == FRONTIER:
                if why == "offline":
                    raise EgressRefusedError("This workspace is offline.", "Allow the connection.")
                world.llm.next_results(ResultStatus.ERROR)

        world.llm.on_call = refuse
    run = world.run(test_set)
    assert run.state is RunState.SUCCEEDED
    frontier = frontier_of(run)
    assert not frontier.available
    expected = {
        "licence": "A sample rule blocks this model.",
        "offline": "This workspace is offline. Allow the connection.",
        "silent": "Sample Frontier does not answer. The sample service failed on purpose.",
    }
    assert (frontier.unavailable_reason or "").startswith(expected[why])
    assert run.score is not None
    assert run.score.passed == 20
    assert live_of(run).comparison is not None
    assert (run.cases_done, run.cases_total) == (40, 40)


def test_a_wrong_reference_shows_as_the_mistake_of_the_reference(world: World) -> None:
    world.llm.wrong = {FRONTIER: {0, 1, 2, 3, 4}}
    run = world.run(world.test_set(20))
    assert run.score is not None
    assert run.score.passed == 20
    frontier = frontier_of(run)
    assert frontier.reference_score is not None
    assert frontier.reference_score.passed == 15
    assert frontier.comparison is not None
    assert (frontier.comparison.fixed, frontier.comparison.broken) == (5, 0)


# --- Stored answers -------------------------------------------------------


def test_a_second_run_uses_stored_answers_and_says_so(world: World) -> None:
    test_set = world.test_set(20)
    first = world.run(test_set)
    assert first.answers_reused == 0
    assert frontier_of(first).answers_reused == 0
    assert world.asked() == {CANDIDATE: 20, FRONTIER: 20, LIVE: 20}
    second = world.run(test_set)
    assert not world.asked()
    assert second.answers_reused == 20
    assert frontier_of(second).answers_reused == 20
    assert live_of(second).answers_reused == 20
    # The time and the cost of the reference are known all the same (VIS-11).
    then = frontier_of(second).performance
    assert then == frontier_of(first).performance
    assert then is not None
    assert (then.latency_p95_ms, then.cost_per_1000_cases_micros is not None) == (100, True)
    assert frontier_of(second).answered_from == frontier_of(first).answered_from
    assert frontier_of(second).model_version == "sample-1"
    assert second.score == first.score


def test_another_candidate_uses_the_stored_answers_of_the_references(world: World) -> None:
    test_set = world.test_set(20)
    world.run(test_set)
    world.asked()
    run = world.run(test_set, OTHER_CANDIDATE)
    assert world.asked() == {OTHER_CANDIDATE: 20}
    assert (run.answers_reused, frontier_of(run).answers_reused) == (0, 20)


def test_other_settings_need_new_answers(world: World) -> None:
    test_set = world.test_set(5)
    world.run(test_set)
    world.asked()
    subject = Subject.version(CANDIDATE, settings=AnswerSettings(max_output_tokens=99))
    run = world.service.run(test_set.id, subject)
    world.service.runs.work(run.id)
    assert world.asked() == {CANDIDATE: 5, FRONTIER: 5, LIVE: 5}


def test_a_hosted_model_that_changed_is_asked_again(world: World) -> None:
    test_set = world.test_set(20)
    world.run(test_set)
    world.asked()
    # A few new cases need an answer, and that answer comes from a newer version.
    world.llm.versions[FRONTIER] = "sample-2"
    newer = world.service.test_sets.change(
        test_set.id,
        base_version=1,
        reason="More cases",
        add=[open_case(n) for n in range(20, 24)],
    )
    run = world.run(newer)
    assert world.asked() == {CANDIDATE: 4, FRONTIER: 24, LIVE: 4}
    frontier = frontier_of(run)
    assert frontier.model_version == "sample-2"
    assert frontier.answers_reused == 0
    assert live_of(run).answers_reused == 20


def test_a_check_of_a_live_version_asks_every_case_again(world: World) -> None:
    test_set = world.test_set(40)
    assert world.run(test_set).score.passed == 40  # type: ignore[union-attr]
    world.asked()
    world.clock.now += timedelta(hours=1)
    # What runs today is worse, for example because the server got another quantized file.
    world.llm.wrong[CANDIDATE] = set(range(10))
    run = world.run(test_set, ask_again=True)
    assert world.asked() == {CANDIDATE: 40}
    assert run.answers_reused == 0
    assert run.score is not None
    assert run.score.passed == 30
    assert frontier_of(run).answers_reused == 40


def test_a_model_that_changes_during_the_run_gives_a_warning(world: World) -> None:
    calls = {"count": 0}

    def change(request: GenerateRequest) -> None:
        if goes_to(request) == FRONTIER:
            calls["count"] += 1
            world.llm.versions[FRONTIER] = "sample-1" if calls["count"] <= 32 else "sample-2"

    world.llm.on_call = change
    run = world.run(world.test_set(40))
    assert frontier_of(run).model_version == "sample-1, sample-2"
    assert any("the model changed while the run asked it" in note for note in run.warnings)


def test_answers_of_a_hosted_model_get_old(world: World) -> None:
    test_set = world.test_set(5)
    world.run(test_set)
    world.asked()
    world.clock.now = world.clock.now.replace(year=2027)
    world.run(test_set)
    # A registered version cannot change behind its name, so only the hosted one is asked.
    assert world.asked() == {FRONTIER: 5}


# --- Errors ---------------------------------------------------------------


def test_a_failed_case_is_tried_again(world: World) -> None:
    world.llm.next_results(ResultStatus.COMPLETE, ResultStatus.ERROR)
    run = world.run(world.test_set(10))
    assert run.score is not None
    assert (run.score.passed, run.score.errors) == (10, 0)
    assert world.asked()[CANDIDATE] == 11


def test_a_case_that_keeps_failing_is_shown_as_an_error(world: World) -> None:
    def fail(request: GenerateRequest) -> None:
        if "question 3?" in str(request.messages) and (goes_to(request) == CANDIDATE):
            world.llm.next_results(ResultStatus.ERROR)

    world.llm.on_call = fail
    run = world.run(world.test_set(10))
    assert run.score is not None
    assert (run.score.cases, run.score.passed, run.score.failed, run.score.errors) == (10, 9, 0, 1)
    assert "1 case ended without a grade. They count as not passed." in run.score.warnings
    assert world.asked()[CANDIDATE] == 12
    # The next run asks this case again, and only this one.
    world.llm.on_call = lambda request: None
    again = world.run(world.service.get_test_set(run.test_set_id))
    assert world.asked() == {CANDIDATE: 1}
    assert again.score is not None
    assert again.score.passed == 10


def _away(world: World, model_id: str) -> None:
    def fail(request: GenerateRequest) -> None:
        if goes_to(request) == model_id:
            world.llm.next_results(ResultStatus.ERROR)

    world.llm.on_call = fail


@pytest.mark.parametrize("already_answered", [0, 40])
def test_a_model_that_is_away_is_noticed_after_a_few_questions(
    world: World, already_answered: int
) -> None:
    test_set = world.test_set(60)
    if already_answered:
        world.run(world.test_set(already_answered))
        world.asked()
    _away(world, CANDIDATE)
    run_id = world.begin(test_set)
    world.service.runs.work(run_id)
    run = world.service.get_run(run_id)
    assert run.state is RunState.PAUSED
    assert "does not answer" in (run.failure_reason or "")
    # Three questions, each tried three times, and at most one more before them.
    assert world.asked()[CANDIDATE] <= 12
    # Nothing was counted as an error, so the run goes on as if nothing had happened.
    world.llm.on_call = lambda request: None
    world.service.runs.resume(run_id)
    world.service.runs.work(run_id)
    score = world.service.get_run(run_id).score
    assert score is not None
    assert (score.passed, score.errors) == (60, 0)


def test_a_case_without_a_reference_answer_is_left_out_of_that_comparison(world: World) -> None:
    def fail(request: GenerateRequest) -> None:
        if "question 3?" in str(request.messages) and (goes_to(request) == FRONTIER):
            world.llm.next_results(ResultStatus.ERROR)

    world.llm.on_call = fail
    comparison = frontier_of(world.run(world.test_set(10))).comparison
    assert comparison is not None
    assert comparison.cases == 9
    assert "1 case has no result there and is left out." in comparison.detail


def test_a_question_that_is_too_long_is_an_error_of_that_case(world: World) -> None:
    world.llm.next_results(TextTooLongError(tokens=9, limit=5, model_name="Sample"))  # type: ignore[arg-type]
    run = world.run(world.test_set(10))
    assert run.score is not None
    assert run.score.errors == 1


def test_cut_and_empty_answers_are_named(world: World) -> None:
    world.llm.next_results(ResultStatus.CUT, ResultStatus.EMPTY)
    run = world.run(world.test_set(10))
    assert run.score is not None
    assert (run.score.passed, run.score.errors) == (8, 0)
    assert any("v4: 1 answer was cut at 1024 tokens." in note for note in run.warnings)


def test_a_loading_model_is_waited_for(world: World) -> None:
    refusal = ModelNotReadyError("The model is loading.", retry_after_seconds=0.01)
    world.llm.next_results(*[refusal] * 25)
    run = world.run(world.test_set(5))
    assert run.score is not None
    assert run.score.passed == 5


def test_the_budget_stops_the_run_and_keeps_what_is_there(world: World) -> None:
    test_set = world.test_set(10)
    world.llm.next_results(
        *[ResultStatus.COMPLETE] * 4, BudgetRefusedError("The budget is used up.", "Raise it.")
    )
    run_id = world.begin(test_set)
    world.service.runs.work(run_id)
    run = world.service.get_run(run_id)
    assert run.state is RunState.PAUSED
    assert run.failure_reason == "The budget is used up. Raise it."
    assert run.score is None
    assert world.asked() == {CANDIDATE: 9}
    world.service.runs.resume(run_id)
    world.service.runs.work(run_id)
    assert world.service.get_run(run_id).state is RunState.SUCCEEDED
    assert world.asked() == {CANDIDATE: 1, FRONTIER: 10, LIVE: 10}


def test_a_subject_that_may_not_run_fails_with_the_reason(world: World) -> None:
    test_set = world.test_set(5)
    world.catalogue.block(CANDIDATE, "A sample rule blocks this model.")
    run = world.run(test_set)
    assert run.state is RunState.FAILED
    assert run.failure_reason == "A sample rule blocks this model. Pick another model."


# --- Pause, interrupt, cancel ---------------------------------------------


@pytest.mark.parametrize("stop_at", [1, 33, 65, 100])
def test_an_interrupted_run_goes_on_without_doing_anything_twice(stop_at: int) -> None:
    world = World()
    judge = GraderConfig(id="judge", kind="judge", settings={"model_id": JUDGE})
    test_set = world.test_set(40, graders=[judge])
    run_id = world.begin(test_set)
    calls = {"count": 0}

    def close_the_app(request: GenerateRequest) -> None:
        calls["count"] += 1
        if calls["count"] == stop_at:
            world.service.runs.stop_all()

    world.llm.on_call = close_the_app
    world.service.runs.work(run_id)
    assert world.service.get_run(run_id).state is RunState.RUNNING
    world.llm.on_call = lambda request: None
    service = world.open()
    assert list(service.runs.unfinished()) == [run_id]
    service.runs.work(run_id)
    run = service.get_run(run_id)
    assert run.state is RunState.SUCCEEDED
    with world.session() as db:
        answers = db.scalar(select(func.count()).select_from(AnswerRow))
        asked = select(AnswerRow.asked_key, AnswerRow.case_id).distinct().subquery()
        graded = select(GradeRow.answer_id).distinct().subquery()
        assert answers == db.scalar(select(func.count()).select_from(asked)) == 120
        grades = db.scalar(select(func.count()).select_from(GradeRow))
        assert grades == db.scalar(select(func.count()).select_from(graded)) == 120


def test_pause_and_resume(world: World) -> None:
    run_id = world.begin(world.test_set(40))

    def pause(request: GenerateRequest) -> None:
        if world.llm.asked.total() == 50:
            world.service.runs.pause(run_id)

    world.llm.on_call = pause
    world.service.runs.work(run_id)
    run = world.service.get_run(run_id)
    assert run.state is RunState.PAUSED
    assert 0 < run.cases_done < run.cases_total
    world.service.runs.work(run_id)  # A paused run does not go on by itself.
    assert world.service.get_run(run_id).state is RunState.PAUSED
    world.llm.on_call = lambda request: None
    assert world.service.runs.resume(run_id).state is RunState.QUEUED
    world.service.runs.work(run_id)
    assert world.service.get_run(run_id).state is RunState.SUCCEEDED
    assert "evaluation.run_paused" in world.audit.actions()
    assert "evaluation.run_resumed" in world.audit.actions()


def test_a_new_live_version_does_not_change_a_run_that_has_started(world: World) -> None:
    run_id = world.begin(world.test_set(5))
    world.registry.live = lambda line_id: None  # type: ignore[method-assign]
    world.choose_frontier(None)
    world.service.runs.work(run_id)
    run = world.service.get_run(run_id)
    assert live_of(run).label == "v3"
    assert frontier_of(run).available


def test_a_cancelled_run_shows_no_result(world: World) -> None:
    test_set = world.test_set([*(open_case(n) for n in range(5)), blind_case(9)])
    run_id = world.begin(test_set, include_blind=True)
    assert world.service.get_test_set(test_set.id).blind_runs_used == 1
    run = world.service.cancel_run(run_id)
    assert run.state is RunState.CANCELLED
    assert run.score is None
    assert run.is_finished
    # Nobody saw a result, so the look at the blind part is given back.
    assert world.service.get_test_set(test_set.id).blind_runs_used == 0
    world.service.runs.work(run_id)
    assert world.service.get_run(run_id).state is RunState.CANCELLED
    assert not world.asked()


def test_a_finished_run_cannot_be_cancelled(world: World) -> None:
    run = world.run(world.test_set(5))
    assert world.service.cancel_run(run.id) == run


@pytest.fixture
def world_on_disk(tmp_path: Path) -> Iterator[World]:
    with file_db(tmp_path) as session:
        yield World(session=session)


def test_the_thread_does_the_runs_and_goes_on_after_a_start(world_on_disk: World) -> None:
    world = world_on_disk
    first = world.begin(world.test_set(5))
    done = threading.Event()
    service = world.service
    finish = service.runs._announce

    def announce(*args: object) -> None:
        finish(*args)  # type: ignore[arg-type]
        done.set()

    service.runs._announce = announce  # type: ignore[assignment, method-assign]
    service.start()
    try:
        assert done.wait(20)
        assert service.get_run(first).state is RunState.SUCCEEDED
        done.clear()
        second = world.begin(service.get_test_set(service.get_run(first).test_set_id))
        assert done.wait(20)
        assert service.get_run(second).state is RunState.SUCCEEDED
    finally:
        started = time.monotonic()
        service.stop()
        assert time.monotonic() - started < 8


# --- Judges ---------------------------------------------------------------

JUDGED = GraderConfig(id="judge", kind="judge", settings={"model_id": JUDGE})


def test_a_judge_that_may_not_be_asked_pauses_the_run(world: World) -> None:
    test_set = world.test_set(10, graders=[JUDGED])
    world.catalogue.block(JUDGE, "A sample rule blocks this judge.")
    run_id = world.begin(test_set)
    world.service.runs.work(run_id)
    run = world.service.get_run(run_id)
    assert run.state is RunState.PAUSED
    assert "A sample rule blocks this judge." in (run.failure_reason or "")
    assert run.cases_done == 15  # Three sides have their answers, and no grades.


def test_a_judge_that_is_away_pauses_the_run_and_no_case_counts_as_an_error(world: World) -> None:
    test_set = world.test_set(40, graders=[JUDGED])
    _away(world, JUDGE)
    run_id = world.begin(test_set)
    world.service.runs.work(run_id)
    run = world.service.get_run(run_id)
    assert run.state is RunState.PAUSED
    assert "The judge does not answer." in (run.failure_reason or "")
    # One question first, then one batch, each tried three times. The other 87 answers wait.
    assert world.asked()[JUDGE] <= 3 + BATCH * TRIES
    world.llm.on_call = lambda request: None
    world.service.runs.resume(run_id)
    world.service.runs.work(run_id)
    score = world.service.get_run(run_id).score
    assert score is not None
    assert (score.passed, score.errors) == (40, 0)


def test_a_version_that_was_trained_here_cannot_judge(world: World) -> None:
    judged = replace(JUDGED, settings={**JUDGED.settings, "model_id": LIVE})
    run = world.run(world.test_set(2, graders=[judged]))
    assert run.state is RunState.PAUSED
    assert "trained here cannot judge" in (run.failure_reason or "")


def test_a_judge_that_fails_on_one_case_gives_one_error(world: World) -> None:
    def fail(request: GenerateRequest) -> None:
        if goes_to(request) == JUDGE and "question 0?" in str(request):
            world.llm.next_results(ResultStatus.ERROR)

    world.llm.on_call = fail
    run = world.run(world.test_set(10, graders=[JUDGED]))
    assert run.score is not None
    assert (run.score.passed, run.score.errors) == (9, 1)


def test_grades_of_an_older_judge_are_not_mixed_with_new_ones(world: World) -> None:
    test_set = world.test_set(10, graders=[JUDGED])
    world.run(test_set)
    assert world.asked()[JUDGE] == 30
    world.run(test_set, OTHER_CANDIDATE)
    assert world.asked() == {OTHER_CANDIDATE: 10, JUDGE: 10}
    world.llm.versions[JUDGE] = "sample-2"
    world.service.test_sets.change(
        test_set.id, base_version=1, reason="One more", add=[open_case(50)]
    )
    world.run(world.service.get_test_set(test_set.id), OTHER_CANDIDATE)
    # The first new grade shows that the judge changed, so all are graded again.
    assert world.asked()[JUDGE] == 33


def test_a_judge_that_changes_during_the_run_gives_a_warning(world: World) -> None:
    def change(request: GenerateRequest) -> None:
        if world.llm.asked[JUDGE] == 5:
            world.llm.versions[JUDGE] = "sample-2"

    world.llm.on_call = change
    run = world.run(world.test_set(10, graders=[JUDGED]))
    assert any("The AI judge changed while the run used it" in note for note in run.warnings)


# --- Model servers --------------------------------------------------------


def test_only_models_that_answer_get_a_server_and_it_stops_again(world: World) -> None:
    test_set = world.test_set(5)
    world.run(test_set)
    started = [endpoint.model.id for endpoint in world.serving.servers.values()]
    assert started == [CANDIDATE, LIVE]
    assert not world.serving.endpoints()
    world.run(test_set)  # Every answer is stored, so nothing has to load.
    assert len(world.serving.servers) == 2


def test_a_model_that_runs_already_keeps_running(world: World) -> None:
    running = world.serving.start(ModelRef.version(LIVE), ServingPurpose.TEST_CHAT)
    world.run(world.test_set(5))
    assert [endpoint.id for endpoint in world.serving.endpoints()] == [running.id]


def test_a_version_that_does_not_load(world: World) -> None:
    world.serving.broken = {CANDIDATE}
    run = world.run(world.test_set(5))
    assert run.state is RunState.FAILED
    assert (run.failure_reason or "").startswith("Sample: this version does not load.")
    world.serving.broken = {LIVE}
    run = world.run(world.service.get_test_set(run.test_set_id))
    assert run.state is RunState.SUCCEEDED
    assert not live_of(run).available


# --- Other subjects -------------------------------------------------------


def test_a_version_is_asked_together_with_its_base_model(world: World) -> None:
    """The licence of the base decides, and `llm` finds the server by the version."""
    world.run(world.test_set(1))
    calls = {(call.request.model_id, call.request.version_id) for call in world.llm.calls}
    assert calls == {(BASE, CANDIDATE), (BASE, LIVE), (FRONTIER, None)}


def test_a_model_that_a_program_of_the_user_runs_needs_no_server(world: World) -> None:
    world.llm.routes[STOCK] = ModelRoute(place=Place.CONNECTION, detail="Sample connection.")
    run_id = world.service.run(world.test_set(2).id, Subject.stock_model(STOCK)).id
    world.service.runs.work(run_id)
    score = world.service.get_run(run_id).score
    assert score is not None
    assert score.passed == 2
    started = {endpoint.model.id for endpoint in world.serving.servers.values()}
    assert started == {LIVE}


def test_a_stock_model_and_a_prompt(world: World) -> None:
    test_set = world.test_set(5, system_prompt="Prompt of the set")
    run = world.service.run(test_set.id, Subject.stock_model(STOCK))
    world.service.runs.work(run.id)
    assert world.service.get_run(run.id).subject.label == "Sample Stock 4B"
    system = {call.request.messages[0].content for call in world.llm.calls}
    assert system == {"Prompt of the set"}
    world.llm.calls.clear()
    run = world.service.run(test_set.id, Subject.with_prompt(STOCK, "Prompt under test"))
    world.service.runs.work(run.id)
    assert {call.request.messages[0].content for call in world.llm.calls} == {"Prompt under test"}


def test_retrieval_gets_passages_and_is_never_reused(world: World) -> None:
    class Index:
        def passages(self, question: str) -> list[str]:
            if "question 2?" in question:
                raise RuntimeError(question)
            return [f"Found for {question}"]

    test_set = world.test_set(5)
    subject = Subject.with_retrieval(STOCK, "sample-index")
    with pytest.raises(SubjectNotUsableError, match="sample-index"):
        world.service.run(test_set.id, subject)
    world.service.register_passage_provider("sample-index", Index())
    for _ in range(2):
        run = world.service.run(test_set.id, subject)
        world.service.runs.work(run.id)
        assert world.asked()[STOCK] == 4
    result = world.service.get_run(run.id)
    assert result.score is not None
    assert (result.score.passed, result.score.errors) == (4, 1)
    question = next(c for c in world.llm.calls if c.request.model_id == STOCK).request.messages[-1]
    assert "[1] Found for Sample question 0?" in question.content


def test_a_subject_that_cannot_be_tested(world: World) -> None:
    test_set = world.test_set(5)
    for subject in (
        Subject.version("nobody"),
        Subject.version(DAMAGED_VERSION_ID),
        Subject.stock_model("nobody"),
        Subject.stock_model(STOCK, settings=AnswerSettings(repeats=0)),
    ):
        with pytest.raises(SubjectNotUsableError):
            world.service.run(test_set.id, subject)
    assert not world.service.list_runs(test_set.line_id)


# --- Repeats, records and the blind part ----------------------------------


def test_repeats_and_settings_are_recorded(world: World) -> None:
    test_set = world.test_set(4)
    settings = AnswerSettings(temperature=0.7, repeats=3, seed=5)
    run = world.service.run(test_set.id, Subject.version(CANDIDATE, settings=settings))
    calls = {"count": 0}

    def sometimes_wrong(request: GenerateRequest) -> None:
        # Question 0 gets one wrong answer of three, and question 1 two of three.
        text, sample = str(request.messages[-1].content), request.sample  # type: ignore[attr-defined]
        wrong = ("question 0?" in text and sample == 0) or ("question 1?" in text and sample < 2)
        world.llm.wrong = {CANDIDATE: {0, 1} if wrong else set()}
        calls["count"] += 1

    world.llm.on_call = sometimes_wrong
    world.service.runs.work(run.id)
    result = world.service.get_run(run.id)
    assert result.subject.settings == settings
    assert world.asked() == {CANDIDATE: 12, FRONTIER: 12, LIVE: 12}
    assert result.score is not None
    assert (result.score.cases, result.score.passed) == (4, 3)
    seeds = {c.request.seed for c in world.llm.calls}
    assert seeds == {5, 6, 7}


def test_the_same_key_gives_the_same_run(world: World) -> None:
    test_set = world.test_set(5)
    first = world.begin(test_set, idempotency_key="sample-key")
    assert world.begin(test_set, idempotency_key="sample-key") == first
    assert len(world.service.list_runs(test_set.line_id)) == 1


def test_the_registry_and_the_run_log_get_the_result(world: World) -> None:
    run = world.run(world.test_set(40), trigger="Dana")
    scores = [s for s in world.registry.get(CANDIDATE).scores if s.evaluation_id == run.id]
    assert {s.against for s in scores} == set(ScoreAgainst)
    whole = next(
        s for s in scores if s.against is ScoreAgainst.SOURCE_TRUTH and s.slice_name is None
    )
    assert (whole.value, whole.cases) == (1.0, 40)
    entries = [e.event for e in world.projects.entries if e.event.run_id == run.id]
    assert [e.outcome for e in entries] == [Outcome.STARTED, Outcome.SUCCEEDED]
    assert entries[0].trigger.name == "Dana"
    assert "evaluation.run_finished" in world.audit.actions()


def test_speed_and_cost_are_measured(world: World) -> None:
    run = world.run(world.test_set(5))
    assert (run.performance.latency_p50_ms, run.performance.latency_p95_ms) == (100, 100)
    assert (run.performance.cost_micros or 0) > 0
    assert any("made-up sample answers" in note for note in run.warnings)


def blind_set(world: World, blind: int = 5, **more: object) -> TestSet:
    cases = [*(open_case(n) for n in range(10)), *(blind_case(n) for n in range(20, 20 + blind))]
    return world.test_set(cases, **more)


def test_the_blind_part_runs_only_when_asked_and_every_run_counts(world: World) -> None:
    test_set = blind_set(world, blind_run_limit=2)
    world.llm.wrong = {CANDIDATE: {20}}
    plain = world.run(test_set)
    assert plain.blind_score is None
    assert plain.score is not None
    assert plain.score.cases == 10
    run = world.run(test_set, include_blind=True)
    assert run.score is not None
    assert run.score.cases == 15
    assert run.blind_score is not None
    assert (run.blind_score.passed, run.blind_score.cases) == (4, 5)
    world.run(test_set, include_blind=True)
    with pytest.raises(BlindLimitReachedError):
        world.begin(test_set, include_blind=True)
    uses = world.service.test_sets.blind_uses(test_set.id)
    assert [use.kind.value for use in uses] == ["refused", "run", "run"]
    assert len(world.service.list_runs(test_set.line_id)) == 3


def test_answers_and_grades_of_blind_cases_are_sealed(world: World) -> None:
    judge = GraderConfig(id="judge", kind="judge", settings={"model_id": JUDGE})
    test_set = blind_set(world, graders=[judge])
    world.run(test_set, include_blind=True)
    with world.session() as db:
        for row in db.scalars(select(AnswerRow)):
            assert (row.body is None) == (row.sealed is not None)
            assert MARKER not in (row.body or "")
        for grade in db.scalars(select(GradeRow)):
            assert MARKER not in (grade.body or "")
        assert db.scalar(select(func.count()).where(AnswerRow.sealed.is_not(None))) == 15
        assert db.scalar(select(func.count()).where(GradeRow.sealed.is_not(None))) == 15


def test_an_opened_blind_part_gives_no_blind_score(world: World) -> None:
    test_set = blind_set(world)
    world.service.test_sets.open_blind(test_set.id, 1, reason="Checking")
    run = world.run(test_set, include_blind=True)
    assert run.blind_score is None
    assert run.score is not None
    assert run.score.cases == 15


def test_an_old_result_stays_and_a_corrected_case_marks_it(world: World) -> None:
    test_set = world.test_set(10)
    old = world.run(test_set)
    key = world.service.test_sets.cases(test_set.id).items[0].key
    newer = world.service.test_sets.change(
        test_set.id,
        base_version=1,
        reason="The reference was wrong",
        update=[CaseChange(key=key, case=open_case(77), was_wrong=True)],
    )
    world.run(newer)
    again = world.service.get_run(old.id)
    assert (again.test_set_version, again.score) == (1, old.score)
    assert again.warnings[0].startswith("1 case of this version turned out to be wrong")
