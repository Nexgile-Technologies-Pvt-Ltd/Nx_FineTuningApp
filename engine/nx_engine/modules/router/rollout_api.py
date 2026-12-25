"""Routes for moving a task from one model to another in steps."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter
from pydantic import Field

from nx_engine.contracts import pricing
from nx_engine.contracts.router import DEFAULT_STEPS, RolloutStep
from nx_engine.core.types import ContractModel, Money, UtcDatetime
from nx_engine.modules.router.rollout_limits import (
    MAX_MINUTES,
    MAX_REQUESTS,
    LimitAction,
    LimitKind,
    LimitState,
    RolloutLimit,
)
from nx_engine.modules.router.rollout_store import Move
from nx_engine.modules.router.rollout_watch import WatchedLimit
from nx_engine.modules.router.service import RouterService
from nx_engine.modules.router.web import Service, logs, money_view

router = APIRouter(prefix="/rollouts")

#: How many moves that have ended the screen shows.
ENDED_SHOWN = 20

Reason = Annotated[str, Field(max_length=500)]


class RolloutPlanStep(ContractModel):
    percent: Annotated[int, Field(ge=1, le=100)]
    min_minutes: Annotated[int, Field(ge=0, le=100_000)] = 0
    min_requests: Annotated[int, Field(ge=0, le=1_000_000_000)] = 0


class RolloutLimitValues(ContractModel):
    """What a person chooses for one value. When the limit is passed, the app acts."""

    kind: LimitKind
    percent: Annotated[float, Field(ge=0, le=100)] | None = Field(
        default=None,
        description="For the quality: the smallest share of scored answers that are as good as "
        "those of the reference. For the errors: the largest share of requests without an answer.",
    )
    milliseconds: Annotated[float, Field(ge=0)] | None = Field(
        default=None, description="For the time: 95% of the answers are complete within it."
    )
    cost: Money | None = Field(default=None, description="For the cost: the mean of a request.")
    action: LimitAction = Field(
        description="`hold` keeps the share, `step_back` goes to the share before, and `to_start` "
        "gives the whole task back to the old model."
    )
    min_requests: Annotated[int, Field(ge=1, le=MAX_REQUESTS)] = Field(
        description="So many of the newest requests count. With fewer, nothing happens."
    )
    minutes: Annotated[int, Field(ge=0, le=MAX_MINUTES)] = Field(
        description="It must be over the limit for so long."
    )
    sample_percent: Annotated[int, Field(ge=1, le=100)] | None = Field(
        default=None, description="For the quality: the share of the answers that gets a score."
    )
    budget: Money | None = Field(
        default=None, description="For the quality: what the scores may cost at most."
    )


class RolloutLimitView(RolloutLimitValues):
    state: LimitState
    measured_percent: float | None
    measured_milliseconds: float | None
    measured_cost: Money | None
    measured_requests: int
    over_since: UtcDatetime | None
    spent: Money | None = Field(description="For the quality: what the scores have cost.")


class RolloutStepView(ContractModel):
    percent: int
    min_minutes: int
    min_requests: int
    state: Literal["done", "now", "later", "left_out"]
    started_at: UtcDatetime | None
    reason: str | None
    author: str | None
    requests: int = Field(description="For the new model, in this step.")
    errors: int = Field(description="Those of them that the new model did not answer.")
    old_requests: int
    without_conversation: int = Field(
        description="Requests that did not name their conversation. The gateway then knows it only "
        "by its texts."
    )
    measured_percent: float | None = Field(description="None before the first request.")


class RolloutView(ContractModel):
    id: str
    task: str
    from_target_id: str
    from_name: str
    to_target_id: str
    to_name: str
    state: Literal["running", "held", "finished", "taken_back"]
    state_reason: str
    is_starting: bool = Field(description="The new model loads. Its share has not begun.")
    percent: int = Field(description="The share that the new model gets now.")
    steps: list[RolloutStepView]
    missing_requests: int
    earliest_next: UtcDatetime | None = Field(description="When the minimum time is over.")
    next_percent: int | None = Field(description="None when there is no later step.")
    later_percents: list[int]
    needs_reason: str | None = Field(
        description="Why the next step needs a reason now. None: it needs none."
    )
    started_at: UtcDatetime
    ended_at: UtcDatetime | None
    limits: list[RolloutLimitView]
    goes_on_alone: bool = Field(
        description="The app takes the next step by itself when every limit was measured and kept."
    )
    alert: str | None = Field(
        description="What the app did by itself, until somebody says that they have seen it."
    )
    alert_at: UtcDatetime | None


class NewRollout(ContractModel):
    task: str
    to_target_id: str
    from_target_id: str | None = Field(
        default=None, description="Only needed when several models get this task now."
    )
    reason: Reason
    steps: list[RolloutPlanStep] | None = Field(
        default=None, description="Leave it out for the usual plan."
    )
    limits: list[RolloutLimitValues] | None = Field(
        default=None, description="One for each value at most."
    )
    goes_on_alone: bool | None = Field(
        default=None,
        description="Let the app take the next step. It needs at least one limit, and it never "
        "goes on with too few requests.",
    )


class RolloutNext(ContractModel):
    reason: Reason | None = None
    percent: int | None = Field(default=None, description="Jump to this later step.")


class RolloutReason(ContractModel):
    reason: Reason


class RolloutModelChoice(ContractModel):
    target_id: str
    name: str
    problem: str | None = Field(description="Why this model cannot get the task.")


class RolloutTaskChoice(ContractModel):
    task: str
    is_moving: bool
    now: list[RolloutModelChoice] = Field(description="The models that get it now.")
    models: list[RolloutModelChoice]


class RolloutChoices(ContractModel):
    tasks: list[RolloutTaskChoice]
    usual_steps: list[RolloutPlanStep]


class RolloutOldFigures(ContractModel):
    """What the model that has the task now did in the last days."""

    name: str
    days: int
    requests: int
    error_percent: float | None
    p95_ms: float | None
    cost: Money | None = Field(description="The mean of a request.")


class RolloutProposal(ContractModel):
    old: RolloutOldFigures | None = Field(
        description="None when several models get the task and nobody has said which one gives it."
    )
    limits: list[RolloutLimitValues] = Field(
        description="A start for the form, worked out from the old model. Nothing counts yet."
    )
    cost_currency: str | None = Field(
        description="The one that the limit must have. None: a request to the new model is free."
    )
    cost_problem: str | None = Field(description="Why the cost cannot have a limit.")
    scoring_problem: str | None = Field(description="Why the quality cannot have a limit.")
    scoring_next_step: str | None


@router.get("")
def list_rollouts(service: Service) -> list[RolloutView]:
    """List the moves that are under way, and then the last ones that have ended."""
    moves = service.rollout_store.every()
    ended = [move for move in moves if not move.is_active][:ENDED_SHOWN]
    return [_view(service, move) for move in [m for m in moves if m.is_active] + ended]


@router.get("/choices")
def list_rollout_choices(service: Service) -> RolloutChoices:
    """Say for each task which models get it now, and which ones could."""
    return RolloutChoices(
        tasks=[
            RolloutTaskChoice.model_validate(choice, from_attributes=True)
            for choice in service.rollouts.choices()
        ],
        usual_steps=[
            RolloutPlanStep.model_validate(step, from_attributes=True) for step in DEFAULT_STEPS
        ],
    )


@router.get("/limits")
def propose_rollout_limits(
    task: str, to_target_id: str, service: Service, from_target_id: str | None = None
) -> RolloutProposal:
    """Propose limits for a move, worked out from what the old model did in the last days."""
    found = service.propose_limits(task, to_target_id, from_target_id)
    old = found.old
    return RolloutProposal(
        old=RolloutOldFigures(
            name=old.name,
            days=old.days,
            requests=old.requests,
            error_percent=100 * old.error_share if old.error_share is not None else None,
            p95_ms=old.p95_ms,
            cost=money_view(old.cost),
        )
        if old is not None
        else None,
        limits=[_limit_values(limit) for limit in found.limits],
        cost_currency=found.cost_currency,
        cost_problem=found.cost_problem,
        scoring_problem=found.scoring_problem.detail if found.scoring_problem else None,
        scoring_next_step=found.scoring_problem.next_step if found.scoring_problem else None,
    )


@router.post("", status_code=201, openapi_extra=logs("router.move_started"))
def start_rollout(body: NewRollout, service: Service) -> RolloutView:
    """Give a new model the first share of a task."""
    steps: tuple[RolloutStep, ...] = DEFAULT_STEPS
    if body.steps is not None:
        steps = tuple(RolloutStep(**step.model_dump()) for step in body.steps)
    move = service.rollouts.start(
        body.task,
        body.to_target_id,
        reason=body.reason,
        steps=steps,
        from_target_id=body.from_target_id,
        limits=[_as_limit(values) for values in body.limits or ()],
        goes_on_alone=bool(body.goes_on_alone),
    )
    return _view(service, move)


@router.post("/{rollout_id}/next", openapi_extra=logs("router.move_step", "router.move_finished"))
def take_next_step(rollout_id: str, body: RolloutNext, service: Service) -> RolloutView:
    """Go to the next step, or jump to a later one."""
    move = service.rollouts.next_step(rollout_id, reason=body.reason, percent=body.percent)
    return _view(service, move)


@router.post("/{rollout_id}/hold", openapi_extra=logs("router.move_held"))
def hold_rollout(rollout_id: str, body: RolloutReason, service: Service) -> RolloutView:
    """Stay at this step. The share does not change."""
    return _view(service, service.rollouts.hold(rollout_id, reason=body.reason))


@router.post("/{rollout_id}/back", openapi_extra=logs("router.move_taken_back"))
def take_rollout_back(rollout_id: str, body: RolloutReason, service: Service) -> RolloutView:
    """Give all of the task back to the old model at once."""
    return _view(service, service.rollouts.take_back(rollout_id, reason=body.reason))


@router.post("/{rollout_id}/seen", openapi_extra=logs("router.move_alert_seen"))
def mark_rollout_alert_seen(rollout_id: str, service: Service) -> RolloutView:
    """Say that somebody has seen what the app did by itself."""
    return _view(service, service.rollouts.alert_seen(rollout_id))


def _as_limit(values: RolloutLimitValues) -> RolloutLimit:
    """A value that is missing becomes a zero, which the check of the limits refuses."""
    amount = values.cost
    threshold = {
        LimitKind.QUALITY: (values.percent or 0) / 100,
        LimitKind.ERRORS: values.percent / 100 if values.percent is not None else -1,
        LimitKind.TIME: values.milliseconds or 0,
        LimitKind.COST: amount.amount_micros * pricing.PICOS_PER_MICRO if amount else 0,
    }[values.kind]
    is_quality = values.kind is LimitKind.QUALITY
    return RolloutLimit(
        kind=values.kind,
        threshold=threshold,
        action=values.action,
        min_requests=values.min_requests,
        minutes=values.minutes,
        currency=amount.currency if amount and values.kind is LimitKind.COST else None,
        sample_percent=values.sample_percent or 0 if is_quality else 0,
        budget=pricing.Money(values.budget.amount_micros, values.budget.currency)
        if values.budget and is_quality
        else None,
    )


def _in_its_unit(limit: RolloutLimit, value: float | None) -> _InItsUnit:
    """The percent, the milliseconds and the cost. Two of them are None."""
    if value is None:
        return None, None, None
    match limit.kind:
        case LimitKind.QUALITY | LimitKind.ERRORS:
            return 100 * value, None, None
        case LimitKind.TIME:
            return None, value, None
        case LimitKind.COST:
            amount = pricing.Money.from_picos(round(value), limit.currency or "USD")
            return None, None, money_view(amount)


type _InItsUnit = tuple[float | None, float | None, Money | None]


def _limit_values(limit: RolloutLimit) -> RolloutLimitValues:
    percent, milliseconds, cost = _in_its_unit(limit, limit.threshold)
    return RolloutLimitValues(
        kind=limit.kind,
        percent=percent,
        milliseconds=milliseconds,
        cost=cost,
        action=limit.action,
        min_requests=limit.min_requests,
        minutes=limit.minutes,
        sample_percent=limit.sample_percent or None,
        budget=money_view(limit.budget),
    )


def _limit_view(service: RouterService, move: Move, one: WatchedLimit) -> RolloutLimitView:
    percent, milliseconds, cost = _in_its_unit(one.limit, one.value)
    spent = service.rollouts.spent_on_scores(move) if one.limit.budget is not None else None
    return RolloutLimitView(
        **_limit_values(one.limit).model_dump(),
        state=one.state,
        measured_percent=percent,
        measured_milliseconds=milliseconds,
        measured_cost=cost,
        measured_requests=one.measured,
        over_since=one.over_since,
        spent=money_view(spent),
    )


def _view(service: RouterService, move: Move) -> RolloutView:
    later = [step.percent for step in move.later_steps]
    why = service.rollouts.why_not_yet(move) if move.is_active else None
    return RolloutView(
        id=move.id,
        task=move.task,
        from_target_id=move.from_target_id,
        from_name=move.from_name,
        to_target_id=move.to_target_id,
        to_name=move.to_name,
        state=move.state.value,
        state_reason=move.state_reason,
        is_starting=move.is_active and move.ready_at is None,
        percent=move.percent,
        steps=[_step_view(move, position) for position in range(len(move.plan))],
        missing_requests=move.missing_requests,
        earliest_next=move.earliest_next if move.is_active else None,
        next_percent=later[0] if later else None,
        later_percents=later,
        needs_reason=why.detail if why is not None else None,
        started_at=move.started_at,
        ended_at=move.ended_at,
        limits=[_limit_view(service, move, one) for one in move.limits],
        goes_on_alone=move.goes_on_alone,
        alert=move.alert,
        alert_at=move.alert_at,
    )


def _step_view(move: Move, position: int) -> RolloutStepView:
    planned = move.plan[position]
    # After a step back, the step counts from its new start.
    taken = next((step for step in reversed(move.steps) if step.position == position), None)
    state: Literal["done", "now", "later", "left_out"] = "done" if taken else "left_out"
    if move.is_active and position >= move.now.position:
        state = "now" if position == move.now.position else "later"
    return RolloutStepView(
        percent=planned.percent,
        min_minutes=planned.min_minutes,
        min_requests=planned.min_requests,
        state=state,
        started_at=taken.started_at if taken else None,
        reason=taken.reason if taken else None,
        author=taken.author if taken else None,
        requests=taken.requests if taken else 0,
        errors=taken.errors if taken else 0,
        old_requests=taken.old_requests if taken else 0,
        without_conversation=taken.without_conversation if taken else 0,
        measured_percent=taken.measured_percent if taken else None,
    )
