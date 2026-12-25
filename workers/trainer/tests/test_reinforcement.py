"""Reinforcement tuning (#130, TRN-13): answers, grades, rewards, the test score and its stop.

The mini model has random weights. These tests prove that the path works: what goes to the
graders, what comes back and what the run does with it. They say nothing about quality.
"""

# The training libraries live only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.training import (
    REWARDS_FOLDER,
    AnswerToScore,
    CheckpointEvent,
    EndEvent,
    Grade,
    GradeProblem,
    GradePurpose,
    GraderCheckEvent,
    GradeRequest,
    Method,
    Reinforcement,
    RewardEvent,
    RewardSample,
    RowsEvent,
    RunFolder,
    StepEvent,
    WarningEvent,
)
from nx_trainer.failures import WorkerFailure
from nx_trainer.reinforcement import GraderDesk, Rewards, repeats_itself
from nx_trainer.rows import QuestionRow
from nx_trainer.testing import COLOURS, grading_desk, of, sample_questions, sample_rows

pytest.importorskip("torch", reason="needs the environment of the worker")

MakeRun = Callable[..., RunFolder]
Train = Callable[..., tuple[int, list[Any]]]

QUICK: dict[str, Any] = {
    "epochs": 1,
    "learning_rate": 0.01,
    "batch_size": 4,
    "gradient_accumulation": 2,
    "max_length": 64,
    "reinforcement": {"answers_per_question": 4, "max_answer_tokens": 16, "check_questions": 4},
}
"""Each step asks two questions, four times each."""

FIRST_LEARN = {"epochs": 10, "learning_rate": 0.01, "batch_size": 4}
"""Supervised tuning before, as usual, so that the random model ends its answers in time."""


def after_learning(
    questions: list[dict[str, Any]], checks: int, settings: dict[str, Any]
) -> list[Any]:
    answers = sample_rows(len(questions))
    return [
        (Method.SFT, answers, answers[:4], FIRST_LEARN),
        (Method.GRPO, questions, questions[:checks], settings),
    ]


def every_answer(passed: bool | None) -> Callable[[GradeRequest], list[Grade]]:
    return lambda request: [Grade(passed=passed, reason="sample") for _ in request.answers]


def names_its_colour(request: GradeRequest) -> list[Grade]:
    """A made-up grader: the answer names the colour of the reference."""
    return [
        Grade(passed=one.reference.split()[-1].rstrip(".") in one.answer, reason="colour")
        for one in request.answers
    ]


class Notes:
    """Stands in for the session: the run folder and the events."""

    def __init__(self, folder: RunFolder) -> None:
        self.folder = folder
        self.events: list[tuple[type, dict[str, Any]]] = []

    def event(self, kind: type, **fields: Any) -> None:
        self.events.append((kind, fields))


def question(number: int = 0) -> QuestionRow:
    row = sample_questions(number + 1)[number]
    text = row["prompt"][0]["content"]
    return QuestionRow(row["row_id"], [1, 2, 3], f"<prompt {number}>", text, row["reference"])


def a_desk(folder: RunFolder, **kwargs: Any) -> GraderDesk:
    return GraderDesk(Notes(folder), 0, lambda: False, **kwargs)  # type: ignore[arg-type]


# Answers that repeat themselves


def test_a_long_answer_that_says_the_same_again_repeats_itself() -> None:
    assert repeats_itself("The colour is red. " * 10)
    assert not repeats_itself("The colour is red. " * 2)  # too short to tell
    varied = " ".join(f"word{i}" for i in range(60))
    assert not repeats_itself(varied)


# The exchange with the engine


def test_the_desk_asks_the_engine_and_tidies_up(tmp_path: Path) -> None:
    folder = RunFolder(tmp_path / "run")
    answers = [AnswerToScore(question="q", answer="a", reference="r")] * 3
    with grading_desk(folder, every_answer(True)) as asked:
        grades = a_desk(folder).grade(5, GradePurpose.TRAIN, answers)
    assert [one.passed for one in grades] == [True, True, True]
    assert asked[0].step == 5 and asked[0].purpose is GradePurpose.TRAIN
    assert list((folder.path / REWARDS_FOLDER).iterdir()) == []


def test_a_refused_judge_stops_the_run_with_its_own_words(tmp_path: Path) -> None:
    folder = RunFolder(tmp_path / "run")
    problem = GradeProblem(
        code="evaluation.answers_not_graded",
        message="The judge may not be used to train a model.",
        next_step="Choose another judge.",
    )
    with grading_desk(folder, lambda _: problem), pytest.raises(WorkerFailure) as failure:
        a_desk(folder).grade(
            1, GradePurpose.TRAIN, [AnswerToScore(question="q", answer="a", reference="r")]
        )
    assert failure.value.code == "evaluation.answers_not_graded"
    assert failure.value.next_step == "Choose another judge."


def test_without_a_reply_the_run_stops_and_says_why(tmp_path: Path) -> None:
    folder = RunFolder(tmp_path / "run")
    with pytest.raises(WorkerFailure) as failure:
        a_desk(folder, silent_after_s=0.2).grade(
            3, GradePurpose.CHECK, [AnswerToScore(question="q", answer="a", reference="r")]
        )
    assert failure.value.code == "graders_silent"
    assert not list((folder.path / REWARDS_FOLDER).glob("ask-*"))


def test_a_cancel_does_not_wait_for_the_grades(tmp_path: Path) -> None:
    folder = RunFolder(tmp_path / "run")
    desk = GraderDesk(Notes(folder), 0, lambda: True)  # type: ignore[arg-type]
    began = time.monotonic()
    grades = desk.grade(
        1, GradePurpose.TRAIN, [AnswerToScore(question="q", answer="a", reference="r")]
    )
    assert grades[0].passed is None and time.monotonic() - began < 5


def test_numbers_go_on_after_a_resume(tmp_path: Path) -> None:
    folder = RunFolder(tmp_path / "run")
    (folder.path / REWARDS_FOLDER).mkdir(parents=True)
    (folder.path / REWARDS_FOLDER / "reply-000007.json").write_text("{}")
    with grading_desk(folder, every_answer(False)) as asked:
        a_desk(folder).grade(
            1, GradePurpose.TRAIN, [AnswerToScore(question="q", answer="a", reference="r")]
        )
    assert asked[0].number == 8


# Rewards


def rewards_for(folder: RunFolder, rows: Sequence[QuestionRow], **settings: Any) -> Rewards:
    notes = Notes(folder)
    desk = GraderDesk(notes, 0, lambda: False)  # type: ignore[arg-type]
    rewards = Rewards(
        notes,  # type: ignore[arg-type]
        0,
        Reinforcement(answers_per_question=2, max_answer_tokens=16, **settings),
        desk,
        rows,
    )  # type: ignore[arg-type]
    rewards.end_tokens = {99}
    return rewards


def test_cut_and_repeating_answers_get_nothing_and_cost_nothing(tmp_path: Path) -> None:
    folder = RunFolder(tmp_path / "run")
    rewards = rewards_for(folder, [question(0)])
    texts = ["fine", "cut short", "The colour is red. " * 10, "fine too"]
    ids = [[5, 99], list(range(16)), [5] * 10 + [99], [6, 99]]
    with grading_desk(folder, every_answer(True)) as asked:
        got = rewards(
            prompts=["p"] * 4,
            completions=texts,
            completion_ids=ids,
            trainer_state=type("State", (), {"global_step": 2})(),
            question=[0] * 4,
        )
    assert got == [1.0, 0.0, 0.0, 1.0]
    # Only the two answers that can earn a reward went to the graders.
    assert [one.answer for one in asked[0].answers] == ["fine", "fine too"]
    assert asked[0].step == 3
    rewards.step_event(3)
    kind, event = rewards.session.events[-1]  # type: ignore[attr-defined]
    assert kind is RewardEvent
    assert event["reward"] == 0.5 and event["cut"] == 0.25 and event["repeats"] == 0.25
    assert event["longest_answer"] == 16
    samples = [
        RewardSample.model_validate_json(line) for line in folder.samples.read_text().splitlines()
    ]
    assert [one.passed for one in samples] == [True, None]
    assert samples[1].cut and "Cut" in samples[1].reason


def test_an_undecided_grade_earns_nothing(tmp_path: Path) -> None:
    folder = RunFolder(tmp_path / "run")
    rewards = rewards_for(folder, [question(0)])
    with grading_desk(folder, every_answer(None)):
        got = rewards(
            prompts=["p"] * 2,
            completions=["a", "b"],
            completion_ids=[[1, 99], [2, 99]],
            trainer_state=type("State", (), {"global_step": 0})(),
            question=[0, 0],
        )
    assert got == [0.0, 0.0]
    rewards.step_event(1)
    assert rewards.session.events[-1][1]["undecided"] == 1.0  # type: ignore[attr-defined]


def test_the_reward_rising_while_the_test_score_falls_counts_as_falls(tmp_path: Path) -> None:
    folder = RunFolder(tmp_path / "run")
    rows = [question(0), question(1)]
    rewards = rewards_for(folder, rows, stop_after_falls=2)
    passing = iter([[True, True], [True, False], [False, False]])  # test scores 1, 0.5 and 0

    def write(asked: Sequence[QuestionRow]) -> list[tuple[str, list[int]]]:
        return [("answer", [1, 99]) for _ in asked]

    def decide(request: GradeRequest) -> list[Grade]:
        return [Grade(passed=one) for one in next(passing)]

    results = []
    with grading_desk(folder, decide):
        for step, reward in ((1, 0.0), (2, 0.5), (3, 1.0)):
            rewards.since_check = [reward]
            results.append(rewards.check(step, rows, write))
    assert [score for score, _ in results] == [1.0, 0.5, 0.0]
    assert [tricked for _, tricked in results] == [False, False, True]
    assert rewards.falls == 2


# The whole run


def test_a_run_learns_from_the_graders_and_shows_its_answers(
    make_run: MakeRun, train: Train
) -> None:
    folder = make_run(stages=after_learning(sample_questions(8), 4, QUICK))
    with grading_desk(folder, names_its_colour) as asked:
        code, events = train(folder)
    assert code == 0, [event for event in events if isinstance(event, (EndEvent, WarningEvent))]
    steps, rewards = of(StepEvent, events), of(RewardEvent, events)
    assert of(RowsEvent, events)[1].total_steps == 4  # 8 questions, 2 a step
    steps = [event for event in steps if event.stage == 1]
    assert [event.step for event in rewards] == [event.step for event in steps] == [1, 2, 3, 4]
    assert any(len(one.answers) for one in asked), "no answer ended in time"
    for event in rewards:
        assert 0 <= (event.reward or 0) <= 1 and event.longest_answer <= 16
    # Each answer either went to the graders or was cut or repeated itself.
    graded = {one.step: len(one.answers) for one in asked if one.purpose is GradePurpose.TRAIN}
    for event in rewards:
        assert graded.get(event.step, 0) == round(8 * (1 - event.cut - event.repeats))
    checks = of(GraderCheckEvent, events)
    assert checks and all(event.falls == 0 or event.test_score is not None for event in checks)
    samples = folder.samples.read_text().splitlines()
    assert 1 <= len(samples) <= 2 * len(rewards)
    assert not list((folder.path / REWARDS_FOLDER).glob("*.json"))
    assert of(EndEvent, events)[-1].state.value == "succeeded"


def test_a_run_stops_when_the_model_learns_a_trick_of_the_graders(
    make_run: MakeRun, train: Train
) -> None:
    """Made up: the training answers pass more and more, the check answers less and less."""
    settings = QUICK | {"reinforcement": QUICK["reinforcement"] | {"stop_after_falls": 2}}
    stages = after_learning(sample_questions(16), 4, settings)
    folder = make_run(stages=stages, checks={"every_steps": 1})

    def decide(request: GradeRequest) -> list[Grade]:
        share = min(1.0, (request.step - 1) / 4)
        if request.purpose is GradePurpose.CHECK:
            share = 1 - share
        passing = round(share * len(request.answers))
        return [Grade(passed=at < passing) for at in range(len(request.answers))]

    with grading_desk(folder, decide):
        code, events = train(folder)
    assert code == 0
    warning = next(e for e in of(WarningEvent, events) if e.code == "reward_without_quality")
    assert warning.step == 3 and "step 1" in (warning.next_step or "")
    assert [event.falls for event in of(GraderCheckEvent, events)] == [0, 1, 2]
    assert of(StepEvent, events)[-1].step == 3  # of 8
    best = [event.step for event in of(CheckpointEvent, events) if event.best and event.stage == 1]
    assert best[-1] == 1
    end = of(EndEvent, events)[-1]
    assert end.state.value == "succeeded" and end.best_step == 1


def test_too_few_questions_for_one_step_say_so(make_run: MakeRun, train: Train) -> None:
    rows = sample_questions(1)
    folder = make_run(stages=[(Method.GRPO, rows, rows, QUICK)])
    code, events = train(folder)
    assert code != 0
    assert of(EndEvent, events)[-1].code == "fewer_questions_than_a_step"


def test_a_question_too_long_for_its_answer_is_left_out(make_run: MakeRun, train: Train) -> None:
    rows = sample_questions(8)
    rows[0]["prompt"][0]["content"] = " ".join(COLOURS * 10)
    folder = make_run(stages=[(Method.GRPO, rows, rows[1:5], QUICK)])
    with grading_desk(folder, every_answer(False)):
        code, events = train(folder)
    assert code == 0
    report = of(RowsEvent, events)[0]
    assert report.dropped_rows >= 1 and "does not fit" in report.dropped[0].reason


def test_a_question_is_written_as_the_model_reads_it_before_its_answer(tokenizer: Any) -> None:
    from nx_trainer.rows import ChatEncoder, RowReport, encode_question_rows

    row = sample_questions(1)[0]
    row["prompt"] = [
        {"role": "user", "content": "Sample form 9: which colour?"},
        {"role": "assistant", "content": "The colour is red."},
        *row["prompt"],
    ]
    report = RowReport()
    (made,) = encode_question_rows(iter([row]), ChatEncoder(tokenizer), 128, 16, report)
    assert made.prompt.endswith("<|im_start|>assistant\n")
    assert made.prompt_ids == tokenizer(made.prompt, add_special_tokens=False)["input_ids"]
    assert made.question == "Sample form 0: which colour?"
    assert made.reference == "The colour is red."
    assert report.total_tokens == len(made.prompt_ids) and report.answer_tokens == 0
