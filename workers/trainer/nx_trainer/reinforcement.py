"""Reinforcement tuning (TRN-13): the model answers each question several times, and the graders
of the app decide which answers pass.

The worker never asks a model or the database itself. It writes the answers of a step to
`rewards/ask-<n>.json` in its run folder and waits for the engine's `rewards/reply-<n>.json`.
docs/decisions/E14.11.md says why, and which parts of TRL 1.20.0 this relies on.
"""

from __future__ import annotations

import math
import statistics
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from nx_engine.contracts.training import (
    REWARDS_FOLDER,
    AnswerToScore,
    Grade,
    GradePurpose,
    GraderCheckEvent,
    GradeReply,
    GradeRequest,
    Reinforcement,
    RewardEvent,
    RewardSample,
    SampleMessage,
    grade_reply_path,
    grade_request_path,
    write_atomically,
)

from nx_trainer.agents import Simulator, Talk, sample_messages, talk_of
from nx_trainer.failures import WorkerFailure
from nx_trainer.rows import QuestionRow
from nx_trainer.session import Session

LOOK_EVERY_S = 0.05
"""How often the worker looks for the reply of the engine (proposed)."""

SILENT_AFTER_S = 15 * 60
"""Without a reply by then, the app is closed or stuck, and the run stops (proposed)."""

REPEATS_FROM_WORDS = 30
"""Shorter answers are never taken for repeating themselves (proposed)."""

FEWEST_NEW_PIECES = 0.5
"""An answer whose pieces of three words are less than half different repeats itself
(proposed)."""

SAMPLES_PER_STEP = 2
"""Answers of each step that the run screen shows: one that passed and one that did not."""

LONGEST_SAMPLE = 4000
"""Characters of an answer that a sample keeps (proposed)."""


def repeats_itself(text: str) -> bool:
    """A model that is paid for length learns to say the same thing again. Such an answer gets no
    reward, whatever the graders say."""
    words = text.split()
    if len(words) < REPEATS_FROM_WORDS:
        return False
    pieces = [tuple(words[at : at + 3]) for at in range(len(words) - 2)]
    return len(set(pieces)) / len(pieces) < FEWEST_NEW_PIECES


class GraderDesk:
    """Asks the engine for grades and waits for them."""

    def __init__(
        self,
        session: Session,
        stage: int,
        cancelled: Callable[[], bool],
        *,
        silent_after_s: float = SILENT_AFTER_S,
    ) -> None:
        self.session = session
        self.stage = stage
        self.cancelled = cancelled
        self.silent_after_s = silent_after_s
        folder = session.folder.path / REWARDS_FOLDER
        # After a resume the engine may still have old files. Their numbers are never used again.
        numbers = [int(path.stem.split("-")[1]) for path in folder.glob("*-*.json")]
        self._number = max(numbers, default=0)

    def grade(
        self, step: int, purpose: GradePurpose, answers: Sequence[AnswerToScore]
    ) -> list[Grade]:
        """One grade for each answer. Undecided ones when the run is cancelled meanwhile."""
        if not answers:
            return []
        self._number += 1
        number, folder = self._number, self.session.folder
        request = GradeRequest(
            number=number, stage=self.stage, step=step, purpose=purpose, answers=tuple(answers)
        )
        asked = grade_request_path(folder, number)
        write_atomically(asked, request.model_dump_json(by_alias=True))
        replied = grade_reply_path(folder, number)
        began = time.monotonic()
        while not replied.is_file():
            if self.cancelled():
                asked.unlink(missing_ok=True)
                return [Grade(passed=None, reason="The run was cancelled.") for _ in answers]
            if time.monotonic() - began > self.silent_after_s:
                asked.unlink(missing_ok=True)
                raise WorkerFailure(
                    "graders_silent",
                    f"The app did not grade the answers of step {step} within "
                    f"{round(self.silent_after_s / 60)} minutes.",
                    "Keep the app open while reinforcement tuning runs. Then resume the run, or "
                    "start it again from its last checkpoint.",
                )
            time.sleep(LOOK_EVERY_S)
        reply = GradeReply.model_validate_json(replied.read_text(encoding="utf-8"))
        asked.unlink(missing_ok=True)
        replied.unlink(missing_ok=True)
        if reply.problem is not None:
            problem = reply.problem
            raise WorkerFailure(
                problem.code,
                problem.message,
                problem.next_step or "Try the graders under Evaluation, then resume the run.",
            )
        if reply.number != number or len(reply.grades) != len(answers):
            raise WorkerFailure(
                "grades_do_not_fit",
                f"The app sent {len(reply.grades)} grades for {len(answers)} answers.",
                "Start the run again. If it happens again, send the run's log to support.",
            )
        return list(reply.grades)


@dataclass(slots=True)
class Answer:
    """One answer of the model, with what became of it."""

    row: QuestionRow
    text: str
    tokens: int
    cut: bool
    repeats: bool = False
    grade: Grade | None = None
    talk: Talk | None = None
    """Tool-using agents: the whole conversation after the question."""

    @property
    def unfinished(self) -> bool:
        return self.talk is not None and self.talk.unfinished

    @property
    def wanted(self) -> bool:
        """Graded. The others get no reward anyway, so nobody pays to grade them."""
        return not self.cut and not self.repeats and not self.unfinished

    @property
    def reward(self) -> float:
        # Cut answers do not count in the loss, but they are compared with the others: an
        # answer that ends in time is worth more.
        if self.grade is None or self.grade.passed is not True:
            return 0.0
        return 1.0 if self.wanted else 0.0

    def sample(
        self,
        stage: int,
        step: int,
        purpose: GradePurpose,
        simulator: Simulator | None,
        max_turns: int,
    ) -> RewardSample:
        reason = self.grade.reason if self.grade else ""
        if self.cut:
            reason = "Cut at the longest answer, so it gets no reward and does not count."
        elif self.repeats:
            reason = "It repeats itself, so it gets no reward."
        elif self.unfinished:
            reason = f"It still called a tool after {max_turns} turns, so it gets no reward."
        conversation: tuple[SampleMessage, ...] = ()
        if self.talk is not None and simulator is not None:
            conversation = sample_messages(self.row.messages, self.talk, simulator, LONGEST_SAMPLE)
        return RewardSample(
            stage=stage,
            step=step,
            question=self.row.question,
            answer=self.text[:LONGEST_SAMPLE],
            reference=self.row.reference,
            passed=self.grade.passed if self.grade else None,
            reason=reason,
            tokens=self.tokens,
            cut=self.cut,
            repeats=self.repeats,
            purpose=purpose,
            conversation=conversation,
            unfinished=self.unfinished,
        )


@dataclass(slots=True)
class StepRewards:
    rewards: list[float]
    answers: list[Answer]
    group: int

    def fields(self, stage: int, step: int) -> dict[str, object]:
        """Of the `reward` event."""
        count = len(self.answers)
        groups = [self.rewards[at : at + self.group] for at in range(0, count, self.group)]
        graded = [one for one in self.answers if one.grade is not None]
        return {
            "stage": stage,
            "step": step,
            "reward": statistics.fmean(self.rewards) if self.rewards else None,
            "reward_spread": statistics.fmean(statistics.pstdev(one) for one in groups)
            if groups
            else None,
            "answer_tokens": statistics.fmean(one.tokens for one in self.answers) if count else 0.0,
            "longest_answer": max((one.tokens for one in self.answers), default=0),
            "cut": sum(one.cut for one in self.answers) / count if count else 0.0,
            "repeats": sum(one.repeats for one in self.answers) / count if count else 0.0,
            "undecided": sum(one.grade.passed is None for one in graded if one.grade) / count
            if count
            else 0.0,
            **self._tool_fields(),
        }

    def _tool_fields(self) -> dict[str, float | None]:
        talks = [one.talk for one in self.answers if one.talk is not None]
        if not talks:
            return {}
        calls = sum(one.calls for one in talks)
        return {
            "tool_calls": calls / len(talks),
            "tool_errors": sum(one.refused for one in talks) / calls if calls else 0.0,
            "unfinished": sum(one.unfinished for one in talks) / len(talks),
        }


class Rewards:
    """The reward function that TRL calls once for the answers of each step, and the checks with
    the validation questions."""

    def __init__(
        self,
        session: Session,
        stage: int,
        settings: Reinforcement,
        desk: GraderDesk,
        rows: Sequence[QuestionRow],
        simulators: tuple[Simulator, Simulator] | None = None,
        max_turns: int = 0,
    ) -> None:
        self.session = session
        self.stage = stage
        self.settings = settings
        self.desk = desk
        self.rows = rows
        self.simulators = simulators
        """Tool-using agents: the one of training, and the one of the test, which also gives
        the answers that training never sees."""
        self.max_turns = max_turns
        self.end_tokens: Collection[int] = ()
        """The backend sets them: the tokens with which the model ends an answer."""
        self.done: dict[int, StepRewards] = {}
        """The steps whose event is not written yet."""
        self.since_check: list[float] = []
        self.__name__ = "graders"  # TRL names the logged values after the function.
        self.falls = 0
        self._last: tuple[float, float] | None = None
        """The reward and the test score of the check before."""

    def __call__(
        self,
        prompts: Sequence[object],
        completions: Sequence[str | Sequence[Mapping[str, Any]]],
        completion_ids: Sequence[Sequence[int]],
        trainer_state: object,
        question: Sequence[int],
        **_: object,
    ) -> list[float]:
        """`question` is the column of the dataset with the number of each row."""
        step = int(getattr(trainer_state, "global_step", 0)) + 1
        answers = [
            self.answer_of(self.rows[number], text, ids)
            for number, text, ids in zip(question, completions, completion_ids, strict=True)
        ]
        self._grade(step, GradePurpose.TRAIN, answers)
        rewards = [one.reward for one in answers]
        self.done[step] = StepRewards(rewards, answers, self.settings.answers_per_question)
        self.since_check += rewards
        self._keep_samples(step, answers, GradePurpose.TRAIN)
        return rewards

    def answer_of(
        self,
        row: QuestionRow,
        said: str | Sequence[Mapping[str, Any]],
        ids: Sequence[int],
        simulator: Simulator | None = None,
    ) -> Answer:
        """`said` is the answer, or with tools the messages after the question."""
        # Generation stops after the end token, which then is the last one. Otherwise the answer
        # reached the longest length and was cut.
        ends = bool(ids) and ids[-1] in self.end_tokens
        cut = len(ids) >= self.settings.max_answer_tokens and not ends
        talk = None
        if not isinstance(said, str):
            assert self.simulators is not None
            talk = talk_of(said, simulator or self.simulators[0])
            said = talk.last
        return Answer(row, said, len(ids), cut, repeats_itself(said), talk=talk)

    def _grade(self, step: int, purpose: GradePurpose, answers: Sequence[Answer]) -> None:
        """Cut answers and those that repeat themselves get no reward anyway, so nobody pays to
        grade them."""
        wanted = [one for one in answers if one.wanted]
        grades = self.desk.grade(
            step,
            purpose,
            [
                AnswerToScore(
                    question=one.row.question, answer=one.text, reference=one.row.reference
                )
                for one in wanted
            ],
        )
        for answer, grade in zip(wanted, grades, strict=True):
            answer.grade = grade

    def _keep_samples(self, step: int, answers: Sequence[Answer], purpose: GradePurpose) -> None:
        passed = [one for one in answers if one.reward > 0]
        failed = [one for one in answers if one.reward == 0]
        chosen = (passed[:1] + failed[:1]) or list(answers[:SAMPLES_PER_STEP])
        path = self.session.folder.samples
        path.parent.mkdir(parents=True, exist_ok=True)
        simulator = None
        if self.simulators is not None:
            simulator = self.simulators[purpose is GradePurpose.CHECK]
        with path.open("a", encoding="utf-8") as out:
            for one in chosen[:SAMPLES_PER_STEP]:
                sample = one.sample(self.stage, step, purpose, simulator, self.max_turns)
                out.write(sample.model_dump_json() + "\n")

    def step_event(self, step: int) -> None:
        """After the step is logged, so that the reward comes after the step in the events."""
        done = self.done.pop(step, None)
        if done is not None:
            self.session.event(RewardEvent, **done.fields(self.stage, step))

    # Checks

    def check(
        self,
        step: int,
        questions: Sequence[QuestionRow],
        write: Callable[
            [Sequence[QuestionRow]],
            Sequence[tuple[str | Sequence[Mapping[str, Any]], Sequence[int]]],
        ],
    ) -> tuple[float | None, bool]:
        """`write` answers the first validation questions without chance, with the simulator of
        the test for an agent. Returns the test score, and whether the run has to stop because
        the model learns a trick of the graders."""
        asked = list(questions[: self.settings.check_questions])
        test = self.simulators[1] if self.simulators else None
        if test is not None:
            test.unseen = 0
        answers = [
            self.answer_of(row, said, ids, test)
            for row, (said, ids) in zip(asked, write(asked), strict=True)
        ]
        self._grade(step, GradePurpose.CHECK, answers)
        if test is not None:
            self._keep_samples(step, answers, GradePurpose.CHECK)
        decided = [one for one in answers if one.grade is None or one.grade.passed is not None]
        score = sum(one.reward for one in decided) / len(decided) if decided else None
        reward = statistics.fmean(self.since_check) if self.since_check else None
        self.since_check = []
        if score is not None and reward is not None:
            if self._last is not None and reward > self._last[0] and score < self._last[1]:
                self.falls += 1
            else:
                self.falls = 0
            self._last = (reward, score)
        self.session.event(
            GraderCheckEvent,
            stage=self.stage,
            step=step,
            test_score=score,
            reward=reward,
            falls=self.falls,
            unseen_tool_answers=test.unseen if test is not None else None,
        )
        return score, self.falls >= self.settings.stop_after_falls


def test_score_as_loss(score: float | None) -> float:
    """The best checkpoint is the one with the lowest loss, so a higher score is a lower one."""
    return math.nan if score is None else 1.0 - score
