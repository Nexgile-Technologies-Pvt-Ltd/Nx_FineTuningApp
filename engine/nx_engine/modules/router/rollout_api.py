"""Routes for moving a task from one model to another in steps."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter
from pydantic import Field

from nx_engine.contracts.router import DEFAULT_STEPS, RolloutState, RolloutStep
from nx_engine.core.types import ContractModel, UtcDatetime
from nx_engine.modules.router.rollout_store import Move
from nx_engine.modules.router.service import RouterService
from nx_engine.modules.router.web import Service, logs

router = APIRouter(prefix="/rollouts")

#: How many moves that have ended the screen shows.
ENDED_SHOWN = 20

Reason = Annotated[str, Field(max_length=500)]


class RolloutPlanStep(ContractModel):
    percent: Annotated[int, Field(ge=1, le=100)]
    min_minutes: Annotated[int, Field(ge=0, le=100_000)] = 0
    min_requests: Annotated[int, Field(ge=0, le=1_000_000_000)] = 0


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
    )


def _step_view(move: Move, position: int) -> RolloutStepView:
    planned = move.plan[position]
    taken = next((step for step in move.steps if step.position == position), None)
    state: Literal["done", "now", "later", "left_out"] = "done"
    if position == move.now.position and move.state in (RolloutState.RUNNING, RolloutState.HELD):
        state = "now"
    elif taken is None:
        state = "later" if move.is_active and position > move.now.position else "left_out"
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
