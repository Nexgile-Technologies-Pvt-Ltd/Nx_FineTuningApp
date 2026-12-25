"""The route that replays the draft of the policy on the requests of the past (RTR-11)."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.contracts import pricing
from nx_engine.contracts.router import RouterNotFoundError
from nx_engine.core.types import ContractModel, Money
from nx_engine.modules.router.replay import (
    Replay,
    ReplayedTask,
    ReplayPrices,
    ReplaySide,
    ReplayWay,
)
from nx_engine.modules.router.web import Service, money_view

router = APIRouter()


class ReplaySideView(ContractModel):
    """What the models cost, how long they took and how good they are."""

    known_cost: list[Money] = Field(
        description="What the log has, for the same model as then. One amount for each currency."
    )
    estimated_cost: list[Money] = Field(
        description="From the tokens of then and the price of another model."
    )
    without_cost: int = Field(description="Requests whose cost nobody can say.")
    p50_ms: float | None
    p95_ms: float | None
    estimated_times: int = Field(
        description="Requests whose time is that of other requests to the same model."
    )
    without_time: int
    test_rate: float | None = Field(
        description="The share of test cases that the models passed, weighted by their requests. "
        "It is never measured on these requests."
    )
    without_tests: int = Field(description="Requests whose model has no test result.")


class ReplayTaskView(ContractModel):
    task: str | None = Field(description="None: the requests without a known task.")
    requests: int
    moved: int = Field(description="Requests that the draft sends to another model.")
    refused: int = Field(
        description="The draft has no model for them. They are not in its cost and its times."
    )
    moved_anyway: int = Field(
        description="Requests that the active policy itself would send to another model today."
    )
    hard_cases_unknown: bool = Field(
        description="The draft has another rule for hard cases. Nobody can say how many "
        "requests it would find."
    )
    before: ReplaySideView = Field(description="What really happened.")
    draft: ReplaySideView
    ways: list[ReplayWay] = Field(description="From which model to which one, the most first.")


class PolicyReplay(ContractModel):
    since: datetime
    until: datetime
    prices: ReplayPrices
    prices_changed: bool = Field(description="A model had another price during this period.")
    requests: int = Field(description="Requests that a model has answered.")
    replayed: int
    every: int = Field(description="1: all of them. 3: each third one.")
    without_answer: int
    without_agent: int
    unknown_names: int = Field(
        description="Their agent named a task that nobody knew. The log does not keep the word."
    )
    can_measure: bool = Field(
        description="The texts are stored, so the models of the draft can answer them again."
    )
    why_not: str
    total: ReplayTaskView
    tasks: list[ReplayTaskView]


# The policy counts for every project, and this names its models.
@router.get("/policy/draft/replay", openapi_extra={"x-right": "look everywhere"})
def replay_policy_draft(
    service: Service,
    days: Annotated[int, Query(ge=1, le=90)] = 30,
    prices: ReplayPrices = ReplayPrices.THEN,
) -> PolicyReplay:
    """Say what the draft would have done with the requests of the last days. No model is asked,
    and nothing is paid or changed."""
    draft = service.routing.policies.draft()
    if draft is None:
        raise RouterNotFoundError(
            "There is no draft of the policy.", next_step="Change the policy to begin one."
        )
    return _view(service.replays.replay(draft.policy, days=days, prices=prices))


def _view(found: Replay) -> PolicyReplay:
    return PolicyReplay(
        since=found.since,
        until=found.until,
        prices=found.prices,
        prices_changed=found.prices_changed,
        requests=found.requests,
        replayed=found.replayed,
        every=found.every,
        without_answer=found.without_answer,
        without_agent=found.without_agent,
        unknown_names=found.unknown_names,
        can_measure=found.can_measure,
        why_not=found.why_not,
        total=_task(found.total),
        tasks=[_task(task) for task in found.tasks],
    )


def _task(found: ReplayedTask) -> ReplayTaskView:
    return ReplayTaskView(
        task=found.task,
        requests=found.requests,
        moved=found.moved,
        refused=found.refused,
        moved_anyway=found.moved_anyway,
        hard_cases_unknown=found.hard_cases_unknown,
        before=_side(found.then),
        draft=_side(found.draft),
        ways=list(found.ways),
    )


def _side(side: ReplaySide) -> ReplaySideView:
    return ReplaySideView(
        known_cost=_money(side.cost.known),
        estimated_cost=_money(side.cost.estimated),
        without_cost=side.cost.unknown_requests,
        p50_ms=side.time.p50_ms,
        p95_ms=side.time.p95_ms,
        estimated_times=side.time.estimated_requests,
        without_time=side.time.unknown_requests,
        test_rate=side.quality.rate,
        without_tests=side.quality.unknown_requests,
    )


def _money(amounts: Iterable[pricing.Money]) -> list[Money]:
    return [view for amount in amounts if (view := money_view(amount)) is not None]
