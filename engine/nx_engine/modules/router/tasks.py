"""The slow work of `router`, in the list of jobs of the app.

A job runs in a process of its own and may not open the database. So each step that needs the
gateway, the ledger or a table runs in the engine.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta
from typing import TYPE_CHECKING, Any, cast

from nx_engine.contracts.evaluation import AnswerToGrade
from nx_engine.contracts.router import Router
from nx_engine.core import jobs, registry
from nx_engine.modules.router.asking import ModelAnswer
from nx_engine.modules.router.confidence import (
    JOB,
    CheckNotPossibleError,
    ConfidenceChecks,
    Question,
)
from nx_engine.modules.router.learned import JOB as TRAIN
from nx_engine.modules.router.learned import LearnedModels, learn_from
from nx_engine.modules.router.learned_cases import TrainingCases
from nx_engine.modules.router.learned_math import StoppedError
from nx_engine.modules.router.learned_store import Trained
from nx_engine.modules.router.link import ModelGaveNoAnswerError

if TYPE_CHECKING:
    from nx_engine.modules.router.service import RouterService

#: Questions at the same time. A service with less room lets them wait (proposed).
AT_ONCE = 4
#: So many failed questions in a row at the start mean that the model does not work.
FAILED_AT_START = 3


def _router() -> RouterService:
    """The one of the open workspace."""
    return cast("RouterService", registry.get(Router))


def _checks() -> ConfidenceChecks:
    return _router().confidence


def _ended(job: jobs.Job) -> None:
    if job.state is not jobs.JobState.SUCCEEDED:
        _checks().job_ended(job)


@jobs.handler(
    JOB,
    title="Test a confidence value",
    time_limit=timedelta(hours=12),
    on_end=_ended,
)
def check_confidence(job: jobs.Running, payload: dict[str, Any]) -> None:
    check_id = str(payload["check_id"])
    questions = job.in_engine(_questions, check_id)
    total = len(questions)
    answered: list[tuple[AnswerToGrade, float]] = []
    unanswered = 0

    # One after the other at the start, so that a model that does not work costs nothing.
    first = 0
    for first, question in enumerate(questions[:FAILED_AT_START], 1):
        answer = job.in_engine(_ask, check_id, first, question.messages)
        job.progress(first, total)
        if isinstance(answer, ModelAnswer):
            if answer.confidence is None:
                job.in_engine(_finish, check_id, [], unanswered)
                return
            answered.append(_graded(question, answer))
            break
        unanswered += 1
        if first == min(FAILED_AT_START, total):
            raise CheckNotPossibleError(answer, next_step="Look at the model, and start again.")

    over = threading.Event()

    def ask(number: int, question: Question) -> ModelAnswer | str | None:
        """None when an error or a person has ended the test meanwhile. The thread below can be
        far behind, and until it knows of that, each further question would be paid."""
        if over.is_set() or job.stopping:
            return None
        try:
            return job.in_engine(_ask, check_id, number, question.messages)
        except BaseException:
            over.set()
            raise

    with ThreadPoolExecutor(AT_ONCE) as pool:
        waiting = {
            pool.submit(ask, number, question): question
            for number, question in enumerate(questions[first:], first + 1)
        }
        try:
            for done, future in enumerate(as_completed(waiting), first + 1):
                if job.stopping:
                    return
                given = future.result()
                if given is None:
                    continue  # The question that ended the test comes, too.
                job.progress(done, total)
                if isinstance(given, ModelAnswer) and given.confidence is not None:
                    answered.append(_graded(waiting[future], given))
                else:
                    unanswered += 1
        finally:
            # After a stop or an error, no other question is paid.
            pool.shutdown(cancel_futures=True)
    job.progress(total, total, "The graders look at the answers")
    job.in_engine(_finish, check_id, answered, unanswered)


def _graded(question: Question, answer: ModelAnswer) -> tuple[AnswerToGrade, float]:
    assert answer.confidence is not None
    to_grade = AnswerToGrade(
        question=question.text, answer=answer.text, reference=question.reference
    )
    return to_grade, answer.confidence


def _questions(check_id: str) -> list[Question]:
    return _checks().questions(check_id)


def _ask(check_id: str, number: int, messages: Sequence[dict[str, str]]) -> ModelAnswer | str:
    """The answer, or in words why there is none. Everything else ends the test."""
    try:
        return _checks().ask(check_id, number, messages)
    except ModelGaveNoAnswerError as error:
        return error.detail


def _finish(
    check_id: str, answered: Sequence[tuple[AnswerToGrade, float]], unanswered: int
) -> None:
    _checks().finish(check_id, answered, unanswered)


# A router model


def _learned() -> LearnedModels:
    return _router().learned


def _training_ended(job: jobs.Job) -> None:
    if job.state is not jobs.JobState.SUCCEEDED:
        _learned().job_ended(job)


@jobs.handler(
    TRAIN,
    title="Train a router model",
    time_limit=timedelta(hours=2),
    on_end=_training_ended,
)
def train_router_model(job: jobs.Running, payload: dict[str, Any]) -> None:
    learned_id = str(payload["learned_id"])
    cases = job.in_engine(_cases, learned_id)

    def on_step(share: float) -> bool:
        job.progress(int(share * 100), 100)
        return not job.stopping

    try:
        trained = learn_from(cases, on_step=on_step)
    except StoppedError:
        return
    job.in_engine(_trained, learned_id, trained)
    job.progress(100, 100)


def _cases(learned_id: str) -> TrainingCases:
    return _learned().cases(learned_id)


def _trained(learned_id: str, trained: Trained) -> None:
    _learned().finish(learned_id, trained)
