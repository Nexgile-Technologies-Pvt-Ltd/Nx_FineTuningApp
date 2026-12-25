"""The engine grades the answers of reinforcement tuning while the worker waits (TRN-13).

The worker never touches the database or a model of the app. It writes `rewards/ask-<n>.json` in
its run folder; this desk grades the answers with the graders of the run (`evaluation`,
`grade_answers`, for the purpose `JUDGE_SHAPING`, booked on the run) and writes
`rewards/reply-<n>.json`. A judge model that is not allowed for training, or a budget that is used
up, becomes a problem in the reply, and the worker stops with it.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

import sqlalchemy as sa
from pydantic import ValidationError

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.evaluation import AnswerToGrade, Evaluation
from nx_engine.contracts.llm import CallContext
from nx_engine.contracts.training import (
    Grade,
    GradeProblem,
    GradeReply,
    GradeRequest,
    RunFolder,
    RunSpec,
    RunState,
    grade_reply_path,
    load_run_file,
    write_atomically,
)
from nx_engine.core import db

from .models import RunRow
from .plan import problem_of

log = logging.getLogger(__name__)

LOOK_EVERY_S = 0.1
"""A step waits for its grades, so the desk looks often. Reading a folder costs little."""
RUNS_EVERY_S = 2.0
"""How often it asks the database which runs are open."""
OPEN = (RunState.QUEUED.value, RunState.RUNNING.value)


class RewardDesk:
    def __init__(
        self, folder: Callable[[str], RunFolder], evaluation: Callable[[], Evaluation]
    ) -> None:
        self._folder = folder
        self._evaluation = evaluation
        self._closing = threading.Event()
        self._thread: threading.Thread | None = None
        self._runs: list[tuple[str, str, str, RunSpec]] = []
        self._runs_at = 0.0

    def watch(self) -> None:
        self._closing.clear()
        self._thread = threading.Thread(target=self._watch, name="training-rewards", daemon=True)
        self._thread.start()

    def stop_watching(self) -> None:
        self._closing.set()
        if self._thread is not None:
            self._thread.join()

    def _watch(self) -> None:
        while not self._closing.wait(LOOK_EVERY_S):
            try:
                for run_id, project_id, line_id, spec in self._open_runs():
                    self.answer(run_id, project_id, line_id, spec)
            except Exception:
                log.exception("the grades of reinforcement tuning could not be given")

    def _open_runs(self) -> list[tuple[str, str, str, RunSpec]]:
        if time.monotonic() - self._runs_at > RUNS_EVERY_S:
            query = sa.select(RunRow.id, RunRow.project_id, RunRow.line_id, RunRow.run_file)
            with db.read_session() as session:
                rows = list(session.execute(query.where(RunRow.state.in_(OPEN))))
            found = []
            for run_id, project_id, line_id, text in rows:
                spec = load_run_file(text)
                if any(stage.grader for stage in spec.stages):
                    found.append((run_id, project_id, line_id, spec))
            self._runs = found
            self._runs_at = time.monotonic()
        return self._runs

    def answer(self, run_id: str, project_id: str, line_id: str, spec: RunSpec) -> int:
        """Grades every request of the run that has no reply yet. Gives how many."""
        folder = self._folder(run_id)
        if not folder.rewards.is_dir():
            return 0  # also a run on a GPU server, whose folder is there
        done = 0
        for ask in sorted(folder.rewards.glob("ask-*.json")):
            try:
                request = GradeRequest.model_validate_json(ask.read_bytes())
            except (OSError, ValidationError):
                continue  # written by a worker that is newer or broken; it waits and says so
            reply = grade_reply_path(folder, request.number)
            if reply.exists():
                continue
            answer = self.grade(request, run_id, project_id, line_id, spec)
            write_atomically(reply, answer.model_dump_json(by_alias=True))
            done += 1
        return done

    def grade(
        self, request: GradeRequest, run_id: str, project_id: str, line_id: str, spec: RunSpec
    ) -> GradeReply:
        try:
            grader = spec.stages[request.stage].grader
        except IndexError:
            grader = None
        if grader is None:
            return GradeReply(
                number=request.number,
                problem=GradeProblem(
                    code="training.no_graders",
                    message=f"Stage {request.stage + 1} of this run has no graders.",
                    next_step="Start the run again from a run file with graders.",
                ),
            )
        try:
            grades = self._evaluation().grade_answers(
                grader.test_set_id,
                [
                    AnswerToGrade(question=one.question, answer=one.answer, reference=one.reference)
                    for one in request.answers
                ],
                version=grader.test_set_version,
                purpose=Purpose.JUDGE_SHAPING,  # the grades shape what the model learns (CAT-5)
                context=CallContext(
                    project_id=project_id, line_id=line_id, job_id=run_id, agent="training.reward"
                ),
            )
        except Exception as error:
            problem = problem_of(error)
            if problem is None:
                log.exception("the graders of run %s failed", run_id)
                problem_found = GradeProblem(
                    code="training.grading_failed",
                    message=f"The graders failed: {type(error).__name__}.",
                    next_step="Resume the run. If it happens again, test the graders again.",
                )
            else:
                problem_found = GradeProblem(
                    code=problem.code, message=problem.detail, next_step=problem.next_step
                )
            return GradeReply(number=request.number, problem=problem_found)
        return GradeReply(
            number=request.number,
            grades=tuple(Grade(passed=one.passed, reason=one.reason) for one in grades),
        )
