"""The budgets of the ledger that cover requests, for the gateway.

`cost` keeps the budgets and decides what counts. The gateway cannot ask it before each
request, because it has to answer in milliseconds, and also while the app is closed. So it
gets how much of each budget is used, and up to which entry of its log. What comes after
that entry, it adds by itself, see ``nx_gateway/budgets.py``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from datetime import UTC

from nx_gateway import settings as gateway

from nx_engine.contracts.cost import (
    Budget,
    BudgetPeriod,
    BudgetScope,
    BudgetState,
    Spending,
    WhenReached,
)
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.shadow_store import job_of, shadow_of

log = logging.getLogger(__name__)

_OWNER = {
    BudgetScope.AGENT: "agent_id",
    BudgetScope.PROJECT: "project_id",
    BudgetScope.LINE: "line_id",
    BudgetScope.JOB: "shadow_id",
}


class GatewayBudgets:
    def __init__(self, parts: Parts, counted: Callable[[], tuple[str | None, int]]) -> None:
        """``counted`` says which entry of the gateway the ledger got last."""
        self._parts = parts
        self._counted = counted
        self._readable = True

    def read(
        self,
        *,
        agents: Iterable[str],
        projects: Iterable[str],
        lines: Iterable[str],
        shadows: Iterable[str],
    ) -> gateway.Budgets | None:
        """None when the ledger cannot be read. The gateway goes on with what it knows."""
        owners = [
            *((BudgetScope.AGENT, i) for i in sorted(set(agents))),
            *((BudgetScope.PROJECT, i) for i in sorted(set(projects))),
            *((BudgetScope.LINE, i) for i in sorted(set(lines))),
            *((BudgetScope.JOB, job_of(i)) for i in sorted(set(shadows))),
        ]
        try:
            # First how far the ledger is, then its amounts. The other way round, an entry
            # in between would count nowhere. This way it may count twice for a moment.
            instance, number = self._counted()
            found = [pair for scope, i in owners for pair in self._parts.cost.budgets(scope, i)]
        except Exception:
            if self._readable:
                log.exception("The budgets cannot be read. The gateway goes on with the last ones")
            self._readable = False
            return None
        self._readable = True
        each = tuple(self._for_gateway(*pair) for pair in found if _covers_requests(pair[0]))
        if not each:
            # Without a budget the gateway has nothing to add up, so it gets no new settings
            # after each request.
            return gateway.Budgets()
        return gateway.Budgets(each=each, counted_instance=instance, counted_number=number)

    def _for_gateway(self, budget: Budget, state: BudgetState) -> gateway.Budget:
        limit = state.limit.total_picos
        month = None
        if budget.period is BudgetPeriod.MONTH:
            month = f"{self._parts.clock().astimezone(UTC):%Y-%m}"
        switches = budget.when_reached is WhenReached.USE_CHEAPER_MODEL
        owner = {_OWNER[budget.scope]: budget.scope_id}
        return gateway.Budget(
            id=state.id,
            name=budget.name,
            currency=state.limit.currency,
            limit_picos=limit,
            used_picos=state.spent.total_picos + state.held.total_picos,
            month=month,
            cheaper_model=budget.cheaper_model if switches else None,
            switch_at_picos=limit * budget.switch_at_percent // 100 if switches else None,
            agent_id=owner.get("agent_id"),
            project_id=owner.get("project_id"),
            line_id=owner.get("line_id"),
            shadow_id=shadow_of(owner.get("shadow_id", "")),
        )


def _covers_requests(budget: Budget) -> bool:
    return budget.spending in (None, Spending.INFERENCE)
