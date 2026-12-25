"""Routes for the test of a confidence value, and for what a rule knows about the questions
that a model was trained on. Both belong to the signs of a hard case."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter
from pydantic import Field

from nx_engine.core.types import ContractModel
from nx_engine.modules.router.confidence import MOST_QUESTIONS, CheckedModel, ConfidenceCheck, State
from nx_engine.modules.router.confidence_math import ConfidenceVerdict, Measured
from nx_engine.modules.router.service import RouterService
from nx_engine.modules.router.web import Service, logs

router = APIRouter(prefix="/confidence")


class ConfidenceAtLimit(ContractModel):
    limit: float
    caught: int = Field(description="Wrong answers below the limit.")
    needless: int = Field(description="Right answers below the limit. They cost twice.")
    sent_percent: float = Field(description="Of all these questions, right and wrong.")


class ConfidenceNumbers(ContractModel):
    right: int
    wrong: int
    verdict: ConfidenceVerdict
    ranks_right_percent: float | None = Field(
        description="Of one wrong and one right answer, how often the wrong one had less "
        "confidence. 50 is a coin toss."
    )
    ranks_right_low_percent: float | None = Field(
        description="With 95% certainty it is not lower than this."
    )
    at_limits: list[ConfidenceAtLimit]


class ConfidenceTest(ContractModel):
    id: str
    state: State
    started_at: datetime
    finished_at: datetime | None
    test_set_id: str
    test_set_version: int
    job_id: str | None
    questions: int
    without_answer: int
    says_confidence: bool | None = Field(description="False: the model gives no such value.")
    numbers: ConfidenceNumbers | None
    problem: str | None
    next_step: str | None


class ConfidenceModel(ContractModel):
    target_id: str
    name: str
    problem: str | None = Field(description="Why its confidence value cannot be tested now.")
    test: ConfidenceTest | None = Field(description="The newest one.")


class TrainingKnowledge(ContractModel):
    """What the sign “the question is unfamiliar” has to go by."""

    name: str
    is_ready: bool
    questions: int
    problem: str | None


class ConfidenceTask(ContractModel):
    task: str
    rule_name: str | None = Field(description="The rule for hard cases of this task.")
    least_confidence: float | None = Field(description="The limit of this rule.")
    models: list[ConfidenceModel] = Field(description="Those that get the task now.")
    training: list[TrainingKnowledge] = Field(
        description="Empty when no rule asks if a question is unfamiliar."
    )


class ConfidenceView(ContractModel):
    most_questions: int
    tasks: list[ConfidenceTask]


class ConfidenceTestBody(ContractModel):
    task: str
    target_id: str


@router.get("", openapi_extra={"x-right": "look everywhere"})
def get_confidence(service: Service) -> ConfidenceView:
    """For each task: how well the confidence value of its models shows their mistakes."""
    return ConfidenceView(most_questions=MOST_QUESTIONS, tasks=_tasks(service))


@router.post(
    "/tests",
    status_code=202,
    openapi_extra={"x-right": "build everywhere"} | logs("router.confidence_check_started"),
)
def test_confidence(service: Service, body: ConfidenceTestBody) -> ConfidenceTest:
    """Ask the model the questions of the test set of a task. This costs their price."""
    return _test_view(service.confidence.start(body.task, body.target_id))


def _tasks(service: RouterService) -> list[ConfidenceTask]:
    policy = service.routing.policies.active().intact()
    found = []
    for task in policy.tasks:
        rule = policy.hard_case_of(task.name)
        models = service.confidence.models_of(task)
        found.append(
            ConfidenceTask(
                task=task.name,
                rule_name=rule.name if rule is not None else None,
                least_confidence=rule.least_confidence if rule is not None else None,
                models=[_model_view(model) for model in models],
                training=_training(service, models) if rule and rule.unfamiliar else [],
            )
        )
    return found


def _training(service: RouterService, models: list[CheckedModel]) -> list[TrainingKnowledge]:
    book = service.routing.without_moves().book
    found = []
    for model in models:
        version_id = book.targets[model.target_id].version_id
        if version_id is None:
            problem = "This model was not trained here, so nobody knows what it has learned."
            found.append(
                TrainingKnowledge(name=model.name, is_ready=False, questions=0, problem=problem)
            )
            continue
        state = service.targets.profiles.state(version_id)
        found.append(
            TrainingKnowledge(
                name=model.name,
                is_ready=state.is_ready,
                questions=state.questions,
                problem=state.problem,
            )
        )
    return found


def _model_view(model: CheckedModel) -> ConfidenceModel:
    return ConfidenceModel(
        target_id=model.target_id,
        name=model.name,
        problem=model.problem,
        test=_test_view(model.check) if model.check is not None else None,
    )


def _test_view(check: ConfidenceCheck) -> ConfidenceTest:
    return ConfidenceTest(
        id=check.id,
        state=check.state,
        started_at=check.started_at,
        finished_at=check.finished_at,
        test_set_id=check.test_set_id,
        test_set_version=check.test_set_version,
        job_id=check.job_id,
        questions=check.questions,
        without_answer=check.without_answer,
        says_confidence=check.says_confidence,
        numbers=_numbers(check.measured) if check.measured is not None else None,
        problem=check.problem,
        next_step=check.next_step,
    )


def _numbers(measured: Measured) -> ConfidenceNumbers:
    total = measured.right + measured.wrong
    return ConfidenceNumbers(
        right=measured.right,
        wrong=measured.wrong,
        verdict=measured.verdict,
        ranks_right_percent=_percent(measured.ranks_right),
        ranks_right_low_percent=_percent(measured.ranks_right_low),
        at_limits=[
            ConfidenceAtLimit(
                limit=at.limit,
                caught=at.caught,
                needless=at.needless,
                sent_percent=round(100 * (at.caught + at.needless) / total, 1),
            )
            for at in measured.at_limits
        ],
    )


def _percent(share: float | None) -> float | None:
    return round(100 * share, 1) if share is not None else None
