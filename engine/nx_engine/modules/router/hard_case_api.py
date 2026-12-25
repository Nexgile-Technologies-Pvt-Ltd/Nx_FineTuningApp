"""Routes for hard cases: how often a stronger model had to answer, why, and at what cost."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.core.types import ContractModel, Money
from nx_engine.modules.router.hard_stats import LEAST_REQUESTS, TaskHardCases
from nx_engine.modules.router.service import RouterService
from nx_engine.modules.router.web import Service, money_view

router = APIRouter(prefix="/hard-cases")


class HardCaseTask(ContractModel):
    task: str | None = Field(description="None: the requests without a known task.")
    rule_name: str | None = Field(description="The rule of the active policy for this task.")
    model_name: str | None = Field(description="The stronger model of this rule.")
    requests: int
    raised: int = Field(description="Requests that the stronger model answered.")
    share_percent: float
    warn_above_percent: int | None
    is_too_many: bool = Field(description="The share is above the limit of the rule.")
    signals: dict[str, int] = Field(
        description="Requests with each sign, `low_confidence`, `failed_check` or `unfamiliar`, "
        "also those that did not go up."
    )
    not_allowed: int
    failed: int
    waiting: int = Field(description="Those whose next question goes up.")
    without_confidence: int = Field(description="The model gave no confidence value for them.")
    cost: list[Money] = Field(description="Of all requests, one amount for each currency.")
    cost_of_stronger: list[Money] = Field(description="Part of the cost.")
    cost_of_unused: list[Money] = Field(description="Part of the cost: answers that nobody got.")
    cost_is_complete: bool


class HardCasesView(ContractModel):
    days: int
    least_requests: int = Field(description="With fewer requests, there is no warning.")
    tasks: list[HardCaseTask]


# The policy counts for every project, and this names its rules and models.
@router.get("", openapi_extra={"x-right": "look everywhere"})
def get_hard_cases(
    service: Service, days: Annotated[int, Query(ge=1, le=365)] = 30
) -> HardCasesView:
    """For each task: how many requests went to a stronger model, why, and what it cost."""
    return HardCasesView(
        days=days,
        least_requests=LEAST_REQUESTS,
        tasks=[_task_view(service, found) for found in service.hard_cases(days=days)],
    )


def _task_view(service: RouterService, found: TaskHardCases) -> HardCaseTask:
    rule = found.rule
    costs = {
        name: [money for amount in amounts if (money := money_view(amount)) is not None]
        for name, amounts in (
            ("cost", found.cost),
            ("cost_of_stronger", found.cost_of_stronger),
            ("cost_of_unused", found.cost_of_unused),
        )
    }
    return HardCaseTask(
        task=found.task,
        rule_name=rule.name if rule is not None else None,
        model_name=service.targets.display_name(rule.model) if rule is not None else None,
        requests=found.requests,
        raised=found.raised,
        share_percent=round(found.share * 100, 1),
        warn_above_percent=rule.warn_above_percent if rule is not None else None,
        is_too_many=found.is_too_many,
        signals=found.signals,
        not_allowed=found.not_allowed,
        failed=found.failed,
        waiting=found.waiting,
        without_confidence=found.without_confidence,
        **costs,
        cost_is_complete=found.cost_is_complete,
    )
