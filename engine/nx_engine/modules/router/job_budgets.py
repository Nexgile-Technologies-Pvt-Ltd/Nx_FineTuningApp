"""The limit on money for something that the router does by itself: a shadow, or scores."""

from __future__ import annotations

from nx_gateway.settings import Target

from nx_engine.contracts.cost import Budget, BudgetPeriod, BudgetScope, CostError
from nx_engine.contracts.pricing import Money
from nx_engine.contracts.router import RouterError
from nx_engine.modules.router.parts import Parts


class BudgetNotSetError(RouterError):
    code = "router.budget_not_set"
    status = 409


def set_job_budget(parts: Parts, name: str, job_id: str, limit: Money, *, reason: str) -> None:
    budget = Budget(
        name=name,
        scope=BudgetScope.JOB,
        scope_id=job_id,
        limit=limit,
        period=BudgetPeriod.TOTAL,
    )
    try:
        parts.cost.set_budget(budget, reason=reason)
    except CostError as error:
        raise BudgetNotSetError(
            f"The limit could not be set. {error.detail}", next_step=error.next_step
        ) from None


def is_free(target: Target) -> bool:
    """A version runs on this computer, also when its model server is still to be started. Its
    hours can cost money, but no single answer does."""
    return target.adds_no_cost or target.version_id is not None
