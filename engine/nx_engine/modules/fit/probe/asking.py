"""Ask the base model a few questions several times, and let the graders decide about the answers."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import batched

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.evaluation import AnswerGrade, AnswerToGrade
from nx_engine.contracts.llm import (
    CallContext,
    CallRefusedError,
    CancelToken,
    GenerateRequest,
    GenerateResult,
    Llm,
    ResultStatus,
    TextTooLongError,
)

from .grading import Graders
from .groups import FitProbeAnswer
from .questions import Question
from .refusals import is_refusal

#: The first answer is the most likely one. The others are drawn at this temperature, as in section 3 of
#: the study.
SPREAD = 0.5
#: Room for one answer, in tokens. The length of the answer in the row says how much is needed (proposed).
LEAST_ROOM, MOST_ROOM = 256, 1_024
_ROOM_FOR_EACH_CHARACTER = 4 / 3
_WAIT_FOR_MODEL = 600.0


class StoppedError(Exception):
    """A person has stopped the probe, or the app ends."""


class NothingWorksError(Exception):
    """No question got an answer. The other rows would fail as well, so they are asked later."""

    next_step = "Look at the model, then go on."


@dataclass(frozen=True, slots=True, kw_only=True)
class ProbeAnswer:
    text: str
    outcome: FitProbeAnswer
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Subject:
    """Who answers, how often, and who grades."""

    model_id: str
    answers: int
    test_set_id: str
    test_set_version: int
    context: CallContext


def room_for(question: Question) -> int:
    needed = int(len(question.reference) * _ROOM_FOR_EACH_CHARACTER)
    return max(LEAST_ROOM, min(MOST_ROOM, needed))


def ask(
    llm: Llm,
    graders: Graders,
    subject: Subject,
    questions: Sequence[Question],
    cancel: CancelToken,
) -> list[tuple[ProbeAnswer, ...]]:
    """All answers to each question, graded."""
    requests = [
        GenerateRequest(
            model_id=subject.model_id,
            messages=question.messages,
            context=subject.context,
            max_output_tokens=room_for(question),
            temperature=SPREAD if number else 0.0,
            sample=number,
            wait_for_model_seconds=_WAIT_FOR_MODEL,
        )
        for question in questions
        for number in range(subject.answers)
    ]
    outcomes: list[GenerateResult | TextTooLongError | None] = [None] * len(requests)
    # The base model is asked as the one that would be tuned. The gate refuses a model that nobody may tune.
    for place, outcome in llm.generate_many(requests, Purpose.BASE, cancel=cancel):
        if isinstance(outcome, CallRefusedError) and not isinstance(outcome, TextTooLongError):
            if cancel.cancelled:
                raise StoppedError
            raise outcome
        outcomes[place] = outcome
    if cancel.cancelled:
        raise StoppedError
    _stop_when_nothing_works(outcomes)
    asked = [question for question in questions for _ in range(subject.answers)]
    answers = _grade(graders, subject, asked, outcomes, cancel)
    if cancel.cancelled:
        raise StoppedError
    return list(batched(answers, subject.answers))


def _stop_when_nothing_works(outcomes: Sequence[GenerateResult | TextTooLongError | None]) -> None:
    failed = [
        one
        for one in outcomes
        if one is None or (isinstance(one, GenerateResult) and _no_answer(one))
    ]
    if outcomes and len(failed) == len(outcomes):
        first = next((one for one in failed if isinstance(one, GenerateResult)), None)
        raise NothingWorksError(_why(first) if first else "No answer came.")


def _no_answer(result: GenerateResult) -> bool:
    if result.status in (ResultStatus.COMPLETE, ResultStatus.CUT):
        return not result.text.strip()
    return result.status is not ResultStatus.REFUSED


def _why(result: GenerateResult) -> str:
    return result.error.detail if result.error else "The model gave no text."


def _grade(
    graders: Graders,
    subject: Subject,
    asked: Sequence[Question],
    outcomes: Sequence[GenerateResult | TextTooLongError | None],
    cancel: CancelToken,
) -> list[ProbeAnswer]:
    answers: list[ProbeAnswer | None] = []
    to_grade: list[AnswerToGrade] = []
    for question, outcome in zip(asked, outcomes, strict=True):
        found = _before_grading(question, outcome)
        answers.append(found)
        if found is None and isinstance(outcome, GenerateResult):
            to_grade.append(
                AnswerToGrade(
                    question=question.text, answer=outcome.text, reference=question.reference
                )
            )
    # People take rows out of the training data with this result. So a judge needs a licence that lets its
    # scores shape training data (CAT-5).
    grades = iter(
        graders.grade_answers(
            subject.test_set_id,
            to_grade,
            version=subject.test_set_version,
            purpose=Purpose.JUDGE_SHAPING,
            context=subject.context,
            cancel=cancel,
        )
        if to_grade
        else ()
    )
    texts = iter(to_grade)
    return [one or _graded(next(texts).answer, next(grades)) for one in answers]


def _graded(text: str, grade: AnswerGrade) -> ProbeAnswer:
    outcome = FitProbeAnswer.UNDECIDED
    if grade.passed is not None:
        outcome = FitProbeAnswer.RIGHT if grade.passed else FitProbeAnswer.WRONG
    return ProbeAnswer(text=text, outcome=outcome, reason=grade.reason)


def _before_grading(
    question: Question, outcome: GenerateResult | TextTooLongError | None
) -> ProbeAnswer | None:
    """The answers that no grader has to read. None for the others."""
    if not isinstance(outcome, GenerateResult):
        reason = outcome.detail if outcome else "No answer came."
        return ProbeAnswer(text="", outcome=FitProbeAnswer.UNDECIDED, reason=reason)
    if outcome.status is ResultStatus.REFUSED:
        return ProbeAnswer(text=outcome.text, outcome=FitProbeAnswer.REFUSED, reason=_why(outcome))
    if _no_answer(outcome):
        return ProbeAnswer(text="", outcome=FitProbeAnswer.UNDECIDED, reason=_why(outcome))
    if is_refusal(outcome.text) and not is_refusal(question.reference):
        reason = "The model declined to answer."
        return ProbeAnswer(text=outcome.text, outcome=FitProbeAnswer.REFUSED, reason=reason)
    return None
