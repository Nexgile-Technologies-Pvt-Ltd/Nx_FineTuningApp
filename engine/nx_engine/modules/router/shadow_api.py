"""Routes for a model that answers in shadow (RTR-12)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.contracts import pricing
from nx_engine.core.types import ContractModel, Money, UtcDatetime
from nx_engine.modules.router.service import RouterService
from nx_engine.modules.router.shadow_math import LEAST_PAIRS, ShadowVerdict
from nx_engine.modules.router.shadow_store import Shadow
from nx_engine.modules.router.shadows import MAX_DAYS
from nx_engine.modules.router.web import Service, logs, money_view

router = APIRouter(prefix="/shadows")

#: How many shadows that have ended the screen shows.
ENDED_SHOWN = 20

Reason = Annotated[str, Field(max_length=500)]
Percent = Annotated[int, Field(ge=1, le=100)]


class ShadowCount(ContractModel):
    code: str
    count: int


class ShadowCosts(ContractModel):
    """What the same requests cost with both models."""

    requests: int
    real: Money
    shadow: Money


class ShadowScores(ContractModel):
    """Both answers to the same request, compared with the same reference."""

    pairs: int
    only_real: int = Field(description="Only the real answer is good.")
    only_shadow: int
    real_good_percent: float | None
    shadow_good_percent: float | None
    difference_low: float | None = Field(
        description="With 95% certainty, the shadow is better by at least this many points. Less "
        "than zero: worse. None with too few pairs."
    )
    difference_high: float | None
    verdict: ShadowVerdict
    waiting: int
    not_scored: int = Field(description="Pairs that nobody could score.")


class ShadowView(ContractModel):
    id: str
    task: str
    target_id: str
    target_name: str
    percent: int
    is_active: bool
    is_scored: bool
    problem: str | None = Field(description="Why its model gives no answers now.")
    scoring_problem: str | None = Field(description="Why the last pair got no score.")
    reason: str
    started_at: UtcDatetime
    started_by: str
    ends_at: UtcDatetime
    ended_at: UtcDatetime | None
    ended_by: str | None
    end_reason: str | None
    limit: Money | None = Field(description="None: nothing of it costs money.")
    spent: Money | None = Field(description="With the scoring.")
    without_price: int = Field(description="Costs that are not in this amount, for no price.")
    answers: int
    calls_tools: int = Field(description="Answers that only call a tool. They cannot be scored.")
    failed: list[ShadowCount] = Field(description="The model gave no answer.")
    skipped: list[ShadowCount] = Field(description="The gateway did not ask the model.")
    real_p50_ms: float | None
    real_p95_ms: float | None
    p50_ms: float | None
    p95_ms: float | None
    costs: list[ShadowCosts] = Field(description="One for each currency.")
    without_cost: int = Field(description="Answers whose cost is not in there.")
    scores: ShadowScores


class ShadowModelChoice(ContractModel):
    target_id: str
    name: str
    problem: str | None = Field(description="Why this model cannot work in shadow.")


class ShadowTaskView(ContractModel):
    task: str
    has_shadow: bool
    now: list[ShadowModelChoice] = Field(description="The models that give the real answers.")
    models: list[ShadowModelChoice]
    scoring_problem: str | None = Field(description="Why its answers cannot be scored.")
    scoring_next_step: str | None


class ShadowChoices(ContractModel):
    tasks: list[ShadowTaskView]
    max_days: int
    least_pairs: int = Field(description="With fewer scored pairs nobody can say who is better.")


class ShadowEstimateView(ContractModel):
    days: float = Field(description="So long the log was looked at.")
    requests: int = Field(description="Real requests of this task in that time.")
    shadows_per_day: float
    cost_now_per_day: list[Money]
    without_cost: int
    is_free: bool = Field(description="No single answer costs money.")
    cost_per_day: Money | None = Field(description="What the shadow adds. None: not known.")
    adds_percent: float | None
    currency: str | None = Field(description="The one that the limit must have.")


class NewShadow(ContractModel):
    task: str
    target_id: str
    percent: Percent
    days: Annotated[int, Field(ge=1, le=MAX_DAYS)]
    limit: Money | None = Field(
        default=None, description="What it may cost at most, with the scoring."
    )
    is_scored: bool = Field(description="Compare both answers with those of the reference.")
    reason: Reason


class ShadowReason(ContractModel):
    reason: Reason


@router.get("", openapi_extra={"x-right": "look everywhere"})
def list_shadows(service: Service) -> list[ShadowView]:
    """List the shadows that run, and then the last ones that have ended."""
    shadows = service.shadow_store.every()
    ended = [shadow for shadow in shadows if not shadow.is_active][:ENDED_SHOWN]
    return [_view(service, shadow) for shadow in [s for s in shadows if s.is_active] + ended]


@router.get("/choices", openapi_extra={"x-right": "look everywhere"})
def list_shadow_choices(service: Service) -> ShadowChoices:
    """Say for each task which models could work in shadow, and if somebody can score them."""
    return ShadowChoices(
        tasks=[
            ShadowTaskView.model_validate(choice, from_attributes=True)
            for choice in service.shadows.choices()
        ],
        max_days=MAX_DAYS,
        least_pairs=LEAST_PAIRS,
    )


@router.get("/estimate", openapi_extra={"x-right": "look everywhere"})
def estimate_shadow(
    service: Service, task: str, target_id: str, percent: Annotated[int, Query(ge=1, le=100)]
) -> ShadowEstimateView:
    """Say what a shadow adds to the costs, by the requests of the last days."""
    found = service.shadows.estimate(task, target_id, percent)
    return ShadowEstimateView(
        days=found.days,
        requests=found.requests,
        shadows_per_day=found.shadows_per_day,
        cost_now_per_day=[_money(amount) for amount in found.cost_now_per_day],
        without_cost=found.without_cost,
        is_free=found.is_free,
        cost_per_day=money_view(found.cost_per_day),
        adds_percent=found.adds_percent,
        currency=found.currency,
    )


@router.post(
    "",
    status_code=201,
    openapi_extra={"x-right": "approve everywhere"} | logs("router.shadow_started"),
)
def start_shadow(body: NewShadow, service: Service) -> ShadowView:
    """Let a model answer a share of the requests of a task, too. Nobody gets its answers."""
    limit = None
    if body.limit is not None:
        limit = pricing.Money(body.limit.amount_micros, body.limit.currency)
    shadow = service.shadows.start(
        body.task,
        body.target_id,
        percent=body.percent,
        days=body.days,
        limit=limit,
        is_scored=body.is_scored,
        reason=body.reason,
    )
    return _view(service, shadow)


@router.post(
    "/{shadow_id}/stop",
    openapi_extra={"x-right": "approve everywhere"} | logs("router.shadow_ended"),
)
def stop_shadow(shadow_id: str, body: ShadowReason, service: Service) -> ShadowView:
    """End a shadow. The real answers go on as before."""
    return _view(service, service.shadows.stop(shadow_id, reason=body.reason))


def _view(service: RouterService, shadow: Shadow) -> ShadowView:
    results = service.shadow_store.results(shadow.id)
    spent, scores, times = service.shadows.spent(shadow), results.scores, results.times
    low, high = scores.difference or (None, None)
    return ShadowView(
        id=shadow.id,
        task=shadow.task,
        target_id=shadow.target_id,
        target_name=shadow.target_name,
        percent=shadow.percent,
        is_active=shadow.is_active,
        is_scored=shadow.is_scored,
        problem=service.shadows.problem_of(shadow) if shadow.is_active else None,
        scoring_problem=shadow.scoring_problem,
        reason=shadow.reason,
        started_at=shadow.started_at,
        started_by=shadow.started_by,
        ends_at=shadow.ends_at,
        ended_at=shadow.ended_at,
        ended_by=shadow.ended_by,
        end_reason=shadow.end_reason,
        limit=money_view(shadow.limit),
        spent=money_view(spent.spent) if spent is not None else None,
        without_price=spent.open_entries if spent is not None else 0,
        answers=results.answers,
        calls_tools=results.calls_tools,
        failed=_counts(results.failed),
        skipped=_counts(shadow.skipped),
        real_p50_ms=times.real_p50_ms,
        real_p95_ms=times.real_p95_ms,
        p50_ms=times.p50_ms,
        p95_ms=times.p95_ms,
        costs=[
            ShadowCosts(requests=c.requests, real=_money(c.real), shadow=_money(c.shadow))
            for c in results.costs
        ],
        without_cost=results.without_cost,
        scores=ShadowScores(
            pairs=scores.pairs,
            only_real=scores.only_real,
            only_shadow=scores.only_shadow,
            real_good_percent=_percent(scores.real_rate),
            shadow_good_percent=_percent(scores.shadow_rate),
            difference_low=_percent(low),
            difference_high=_percent(high),
            verdict=scores.verdict,
            waiting=results.waiting,
            not_scored=results.not_scored,
        ),
    )


def _counts(found: Mapping[str, int]) -> list[ShadowCount]:
    """The most frequent one first."""
    ordered = sorted(found.items(), key=lambda pair: (-pair[1], pair[0]))
    return [ShadowCount(code=code, count=count) for code, count in ordered]


def _percent(share: float | None) -> float | None:
    return 100 * share if share is not None else None


def _money(amount: pricing.Money) -> Money:
    view = money_view(amount)
    assert view is not None
    return view
