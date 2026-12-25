"""Routes for the router model: training, its exam, switching it on, and trying a question."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter
from pydantic import Field

from nx_engine.contracts import pricing
from nx_engine.core.types import ContractModel, Money
from nx_engine.modules.router.learned import LearnedTask
from nx_engine.modules.router.learned_cases import LEAST_CASES, LEAST_DIFFERENT, LEAST_MODELS
from nx_engine.modules.router.learned_exam import Compared, ExamResult, Way
from nx_engine.modules.router.learned_store import DONE, RouterModel, State
from nx_engine.modules.router.learned_use import ChangeOfUse, Use
from nx_engine.modules.router.service import RouterService
from nx_engine.modules.router.web import Service, logs, money_view

router = APIRouter(prefix="/router-models")

#: Amounts are for so many requests. For one, most of them are far below a cent.
REQUESTS = 1_000


class RouterModelCandidate(ContractModel):
    target_id: str
    name: str
    problem: str | None = Field(description="Why a router model cannot learn about it now.")


class RouterModelShare(ContractModel):
    target_id: str
    name: str
    percent: float


class RouterModelWay(ContractModel):
    """What one way to choose the models would have done with the cases of the exam."""

    right_percent: float
    answers_cost: Money = Field(description="The price of 1,000 answers.")
    whole_cost: Money = Field(description="With what the wrong ones among them cost.")
    models: list[RouterModelShare]


class RouterModelExam(ContractModel):
    """One rule, for all requests that can choose from the same models."""

    rule_name: str
    models: list[str]
    data_class: str | None = Field(description="One example of such a request.")
    region: str | None
    user_group: str | None
    cases: int
    other_choices: int = Field(description="Cases in which it does not choose as the rule does.")
    decided_percent: float = Field(description="Cases in which it was sure enough to decide.")
    rule: RouterModelWay
    best: RouterModelWay = Field(description="Always the best model.")
    best_name: str
    router: RouterModelWay
    saves: Money = Field(description="For 1,000 requests, against the rule. Below 0: more.")
    saves_at_least: Money = Field(description="With 95% certainty.")
    saves_at_most: Money
    result: ExamResult


class RouterModelChange(ContractModel):
    kind: ChangeOfUse
    name: str | None
    now_percent: float
    exam_percent: float


class RouterModelUse(ContractModel):
    """The newest requests since it is on."""

    requests: int
    decided_percent: float
    familiar_percent: float
    wanted: list[RouterModelShare]
    changes: list[RouterModelChange] = Field(
        description="Large differences to the exam. Then a new check makes sense."
    )


class TrainedModel(ContractModel):
    target_id: str
    name: str
    right_percent: float | None = Field(description="Good answers in the cases of the training.")


class RouterModelView(ContractModel):
    id: str
    task: str
    state: State
    job_id: str | None
    started_at: datetime
    started_by: str
    finished_at: datetime | None
    test_set_version: int
    wrong: Money = Field(description="What one wrong answer costs.")
    cases: int
    exam_cases: int
    models: list[TrainedModel]
    exams: list[RouterModelExam]
    is_on: bool
    turned_on_at: datetime | None
    turned_on_by: str | None
    works_with: list[str] = Field(description="The rules that it beats now.")
    moves_in_steps: bool = Field(
        description="The task moves to another model in steps. Until the end, it decides nothing."
    )
    use: RouterModelUse | None = Field(description="None when it is off.")
    problem: str | None
    next_step: str | None


class RouterModelTask(ContractModel):
    task: str
    models: list[RouterModelCandidate]
    test_set_name: str | None
    test_set_version: int | None
    cases: int
    different: int = Field(description="Cases that some models do well and others do not.")
    missing: list[str] = Field(description="Why a training is not possible now.")
    currency: str | None = Field(description="The one of the prices of these models.")
    newest: RouterModelView | None
    active: RouterModelView | None = Field(description="The one that is on.")


class RouterModels(ContractModel):
    least_cases: int
    least_different: int
    least_models: int
    tasks: list[RouterModelTask]


class RouterModelTraining(ContractModel):
    task: str
    wrong: Money = Field(description="What one wrong answer costs. An estimate is enough.")


class RouterModelQuestion(ContractModel):
    question: Annotated[str, Field(min_length=1, max_length=20_000)]


class RouterModelGuess(ContractModel):
    target_id: str
    name: str
    good_percent: float = Field(description="How likely a good answer is.")
    answers_cost: Money = Field(description="The price of 1,000 answers.")
    whole_cost: Money = Field(description="With what the wrong ones among them would cost.")


class RouterModelAnswer(ContractModel):
    target_name: str = Field(description="The model that would get this question.")
    rule_target_name: str = Field(description="The one of the rule.")
    decided: bool
    is_familiar: bool
    confidence: float
    guesses: list[RouterModelGuess]


@router.get("", openapi_extra={"x-right": "look everywhere"})
def get_router_models(service: Service) -> RouterModels:
    """For each task: what a router model could learn from, and how well the last one does."""
    return RouterModels(
        least_cases=LEAST_CASES,
        least_different=LEAST_DIFFERENT,
        least_models=LEAST_MODELS,
        tasks=[_task_view(service, task) for task in service.learned.tasks()],
    )


@router.post(
    "",
    status_code=202,
    openapi_extra={"x-right": "build everywhere"} | logs("router.router_model_training_started"),
)
def train_router_model(service: Service, body: RouterModelTraining) -> RouterModelView:
    """Train a router model with the test results of a task. It asks no model."""
    wrong = pricing.Money(body.wrong.amount_micros, body.wrong.currency)
    return _view(service, service.learned.start(body.task, wrong))


@router.post(
    "/{learned_id}/on",
    openapi_extra={"x-right": "approve everywhere"}
    | logs("router.router_model_turned_on", "router.router_model_turned_off"),
)
def turn_router_model_on(service: Service, learned_id: str) -> RouterModelView:
    """Let it choose where it beats the rules. Another one of this task goes off."""
    return _view(service, service.learned.turn_on(learned_id))


@router.post(
    "/{learned_id}/off",
    openapi_extra={"x-right": "approve everywhere"} | logs("router.router_model_turned_off"),
)
def turn_router_model_off(service: Service, learned_id: str) -> RouterModelView:
    """Let the rules decide alone again."""
    return _view(service, service.learned.turn_off(learned_id))


@router.post(
    "/{learned_id}/questions",
    openapi_extra={"x-right": "look everywhere", "x-audit": "It only answers what would happen."},
)
def try_question(service: Service, learned_id: str, body: RouterModelQuestion) -> RouterModelAnswer:
    """Say which model a question would get. It is not stored, and no model gets it."""
    tried = service.learned.try_question(learned_id, body.question)
    advice = tried.decision.advice
    assert advice is not None
    currency = service.learned.get(learned_id).wrong.currency
    return RouterModelAnswer(
        target_name=tried.names[tried.decision.plan[0]],
        rule_target_name=tried.names[tried.rule_target_id],
        decided=advice.decided,
        is_familiar=advice.is_familiar,
        confidence=advice.confidence,
        guesses=[
            RouterModelGuess(
                target_id=target_id,
                name=name,
                good_percent=100 * advice.chances[target_id],
                answers_cost=_for_many(tried.answer_picos[target_id], currency),
                whole_cost=_for_many(tried.with_mistakes_picos[target_id], currency),
            )
            for target_id, name in tried.names.items()
        ],
    )


def _task_view(service: RouterService, task: LearnedTask) -> RouterModelTask:
    material = task.material
    return RouterModelTask(
        task=task.task,
        models=[
            RouterModelCandidate(target_id=m.target_id, name=m.name, problem=m.problem)
            for m in material.models
        ],
        test_set_name=material.test_set_name,
        test_set_version=material.test_set_version,
        cases=len(material.keys),
        different=material.different,
        missing=list(material.missing),
        currency=task.currency,
        newest=_view(service, task.newest) if task.newest is not None else None,
        active=_view(service, task.active) if task.active is not None else None,
    )


def _view(service: RouterService, model: RouterModel) -> RouterModelView:
    names = {one.target_id: one.name for one in model.models}
    exams = sorted(service.learned.compared(model.id), key=lambda e: -len(e.target_ids))
    rules = service.routing.policies.active().intact().rules
    rule_names = {rule.id: rule.name for rule in rules}
    use = service.learned.use_of(model, exams) if model.is_on else None
    better = [exam.rule_id for exam in exams if exam.result is ExamResult.BETTER]
    return RouterModelView(
        id=model.id,
        task=model.task,
        state=model.state,
        job_id=model.job_id,
        started_at=model.started_at,
        started_by=model.started_by,
        finished_at=model.finished_at,
        test_set_version=model.test_set_version,
        wrong=Money(amount_micros=model.wrong.micros, currency=model.wrong.currency),
        cases=model.cases,
        exam_cases=model.exam_cases,
        models=[
            TrainedModel(
                target_id=one.target_id,
                name=one.name,
                right_percent=100 * one.passed_in_training if model.state == DONE else None,
            )
            for one in model.models
        ],
        exams=[_exam_view(e, names, rule_names, model.wrong.currency) for e in exams],
        is_on=model.is_on,
        turned_on_at=model.turned_on_at,
        turned_on_by=model.turned_on_by,
        works_with=[rule_names[rule_id] for rule_id in dict.fromkeys(better)],
        moves_in_steps=any(m.task == model.task for m in service.snapshot().book.settings.moves),
        use=_use_view(use, names) if use is not None else None,
        problem=model.problem,
        next_step=model.next_step,
    )


def _exam_view(
    exam: Compared, names: Mapping[str, str], rule_names: Mapping[str, str], currency: str
) -> RouterModelExam:
    def way(found: Way) -> RouterModelWay:
        return RouterModelWay(
            right_percent=100 * found.right,
            answers_cost=_for_many(found.answer_picos, currency),
            whole_cost=_for_many(found.with_mistakes_picos, currency),
            models=_shares(found.models, names),
        )

    return RouterModelExam(
        rule_name=rule_names[exam.rule_id],
        models=[names[target_id] for target_id in exam.target_ids],
        data_class=exam.data_class,
        region=exam.region,
        user_group=exam.user_group,
        cases=exam.cases,
        other_choices=exam.other_choices,
        decided_percent=100 * exam.decided,
        rule=way(exam.rule),
        best=way(exam.best),
        best_name=names[exam.best_target_id],
        router=way(exam.router),
        saves=_for_many(exam.saves_picos, currency),
        saves_at_least=_for_many(exam.saves_at_least, currency),
        saves_at_most=_for_many(exam.saves_at_most, currency),
        result=exam.result,
    )


def _use_view(use: Use, names: Mapping[str, str]) -> RouterModelUse:
    return RouterModelUse(
        requests=use.requests,
        decided_percent=100 * use.decided,
        familiar_percent=100 * use.familiar,
        wanted=_shares(use.wanted, names),
        changes=[
            RouterModelChange(
                kind=change.kind,
                name=names[change.target_id] if change.target_id is not None else None,
                now_percent=100 * change.now,
                exam_percent=100 * change.in_exam,
            )
            for change in use.changes
        ],
    )


def _shares(shares: Mapping[str, float], names: Mapping[str, str]) -> list[RouterModelShare]:
    ordered: Sequence[tuple[str, float]] = sorted(shares.items(), key=lambda one: -one[1])
    return [
        RouterModelShare(target_id=target_id, name=names[target_id], percent=100 * share)
        for target_id, share in ordered
    ]


def _for_many(picos: float, currency: str) -> Money:
    micros, rest = divmod(round(picos * REQUESTS), pricing.PICOS_PER_MICRO)
    view = money_view(pricing.Money(micros, currency, rest))
    assert view is not None
    return view
