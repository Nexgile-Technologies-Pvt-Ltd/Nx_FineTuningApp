"""What the ledger keeps for a model line and for a project, and what stays when one is deleted."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from nx_engine.contracts.cost import BudgetScope, CostFilter, GroupBy
from nx_engine.contracts.projects import (
    LineAction,
    LineBlocker,
    LineHolding,
    Stage,
    StageState,
    StageStatus,
)
from nx_engine.core.types import utc_now

if TYPE_CHECKING:
    from .service import CostService

_STAYS = "The ledger stays complete, so that the totals of past months stay right."


class CostOfALine:
    """The `LineParticipant` and `ProjectParticipant` of this module."""

    module = "cost"
    stages: Sequence[Stage] = ()

    def __init__(self, cost: CostService) -> None:
        self._cost = cost

    def stage_status(self, line_id: str, stage: Stage) -> StageStatus:
        return StageStatus(
            stage=stage, state=StageState.NOT_AVAILABLE, reason="Costs are no stage."
        )

    def blockers(self, line_id: str, action: LineAction) -> Sequence[LineBlocker]:
        """The work that costs money stops the deletion itself."""
        return ()

    def holdings(self, line_id: str) -> Sequence[LineHolding]:
        return self._holdings(BudgetScope.LINE, line_id, CostFilter(line_id=line_id))

    def delete_line(self, line_id: str) -> None:
        self._delete(BudgetScope.LINE, line_id, "The model line was deleted.")
        self._cost.finance.live.end_line(line_id, utc_now())

    def project_blockers(self, project_id: str, action: LineAction) -> Sequence[LineBlocker]:
        return ()

    def project_holdings(self, project_id: str) -> Sequence[LineHolding]:
        """The costs of its lines are counted with each line."""
        chosen = CostFilter(project_id=project_id, line_id="")
        return self._holdings(BudgetScope.PROJECT, project_id, chosen)

    def delete_project(self, project_id: str) -> None:
        self._delete(BudgetScope.PROJECT, project_id, "The project was deleted.")

    def _holdings(
        self, scope: BudgetScope, owner_id: str, chosen: CostFilter
    ) -> Sequence[LineHolding]:
        found = [
            LineHolding(kind="budgets", count=len(self._cost.budgets(scope, owner_id))),
            LineHolding(
                kind="costs in the ledger",
                count=self._cost.totals(GroupBy.NOTHING, chosen).total.entries,
                kept_because=_STAYS,
            ),
        ]
        return [one for one in found if one.count]

    def _delete(self, scope: BudgetScope, owner_id: str, because: str) -> None:
        for budget, _ in self._cost.budgets(scope, owner_id):
            if budget.id is not None:
                self._cost.remove_budget(budget.id, because)
