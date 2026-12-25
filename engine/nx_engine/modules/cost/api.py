"""Routes of the ledger and the budgets. The app adds `/api/v1/cost` in front of each path."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import Field

from nx_engine.contracts import pricing
from nx_engine.contracts.cost import (
    Activity,
    Budget,
    BudgetPeriod,
    BudgetScope,
    BudgetState,
    Cost,
    CostFilter,
    GroupBy,
    Spending,
    TotalRow,
    WhenReached,
)
from nx_engine.contracts.projects import Projects
from nx_engine.core import registry
from nx_engine.core.types import BigInt, ContractModel, Id, Money, Page, UtcDatetime
from nx_engine.core.web import PageQuery

from . import rules
from .finance import api as finance
from .names import CostOwner, names
from .savings import api as savings
from .service import CostService
from .views import CostEntryView, entry_viewer, money

router = APIRouter()
router.include_router(finance.router)
router.include_router(savings.router)

Amount = Annotated[
    str,
    Field(max_length=40, description="An exact amount as text, such as `4.29`."),
]


# --- What goes out ------------------------------------------------------------------------------------


class CostTotal(ContractModel):
    """The sum of some costs. Each currency has an amount of its own."""

    key: str | None = Field(description="Empty when the cost is not assigned.")
    label: str
    amounts: list[Money] = Field(description="Empty when all of it was free or has no price yet.")
    entries: int
    open_entries: int = Field(description="Costs whose price is unknown. They are not in the sum.")
    estimated_entries: int
    input_tokens: BigInt
    output_tokens: BigInt
    gpu_seconds: BigInt


class CostTotals(ContractModel):
    """Costs added up. Every way of grouping gives the same `total`."""

    group_by: GroupBy
    rows: list[CostTotal]
    total: CostTotal


class CostEntryDetails(ContractModel):
    """One cost with what was added later to put it right."""

    entry: CostEntryView
    corrections: list[CostEntryView]
    amount_now: Money | None = Field(description="With all corrections. Empty without a price.")
    exact_now: str | None


class BudgetView(ContractModel):
    """A limit and where it stands."""

    id: Id
    name: str
    scope: BudgetScope
    scope_id: str
    scope_label: str
    spending: Spending | None = Field(description="Empty when it covers training and inference.")
    period: BudgetPeriod
    limit: Money
    spent: Money
    held: Money = Field(description="Reserved for work that is under way.")
    left: Money
    percent_used: float
    open_entries: int = Field(description="Costs without a price. The budget cannot count them.")
    when_reached: WhenReached
    cheaper_model: str | None
    switch_at_percent: int


class BudgetList(ContractModel):
    """Every budget."""

    items: list[BudgetView]


class OwnerList(ContractModel):
    """The projects, lines, agents or jobs that have costs."""

    items: list[CostOwner]


# --- What comes in ------------------------------------------------------------------------------------


class CorrectionInput(ContractModel):
    """The right amount for a cost."""

    amount: Amount
    currency: str = Field(max_length=3)
    reason: str = Field(max_length=1000)


class BudgetInput(ContractModel):
    """A limit. The same owner, spending and period have one limit, so this also changes it."""

    name: str = Field(min_length=1, max_length=300)
    scope: BudgetScope
    scope_id: str = Field(min_length=1, max_length=200)
    spending: Spending | None = None
    period: BudgetPeriod = BudgetPeriod.MONTH
    limit: Amount
    currency: str = Field(max_length=3)
    when_reached: WhenReached = WhenReached.STOP
    cheaper_model: str | None = Field(default=None, max_length=300)
    switch_at_percent: int = 80
    reason: str = Field(default="", max_length=1000, description="Needed when the limit goes up.")


class BudgetRemoval(ContractModel):
    """Why the limit goes away."""

    reason: str = Field(max_length=1000)


def _filter(
    start: UtcDatetime | None = None,
    end: UtcDatetime | None = None,
    project_id: str | None = None,
    line_id: str | None = None,
    job_id: str | None = None,
    agent_id: str | None = None,
    business_unit: str | None = None,
    cost_centre: str | None = None,
    activity: Activity | None = None,
    known_at: Annotated[
        UtcDatetime | None, Query(description="Leave out what was recorded after this time.")
    ] = None,
    open_only: Annotated[bool, Query(description="Only costs without a price.")] = False,
    idle: Annotated[
        bool | None,
        Query(description="True: only GPU time in which a model server waited. False: worked."),
    ] = None,
) -> CostFilter:
    return CostFilter(
        start=start,
        end=end,
        project_id=project_id,
        line_id=line_id,
        job_id=job_id,
        agent_id=agent_id,
        business_unit=business_unit,
        cost_centre=cost_centre,
        activity=activity,
        known_at=known_at,
        open_only=open_only,
        idle=idle,
    )


FilterQuery = Annotated[CostFilter, Depends(_filter)]
"""An empty text asks for what is not assigned, such as `?business_unit=`."""


# --- Routes -------------------------------------------------------------------------------------------


@router.get("/totals")
def get_totals(chosen: FilterQuery, group_by: GroupBy = GroupBy.NOTHING) -> CostTotals:
    """Add up the costs. Amounts are rounded here and nowhere before."""
    totals = _cost().totals(group_by, chosen)
    name = names(registry.get(Projects), _SCOPE_OF.get(group_by))
    return CostTotals(
        group_by=group_by,
        rows=[_total(row, name) for row in totals.rows],
        total=_total(totals.total, lambda _: "Total"),
    )


@router.get("/entries")
def list_entries(page: PageQuery, chosen: FilterQuery) -> Page[CostEntryView]:
    """List the costs behind a total, in the order in which they were recorded."""
    found = _cost().entries(chosen, cursor=page.cursor, limit=page.limit)
    show = entry_viewer()
    return Page(items=[show(entry) for entry in found.items], next_cursor=found.next_cursor)


@router.get("/entries/{entry_id}")
def get_entry(entry_id: Id) -> CostEntryDetails:
    """Return one cost and its corrections."""
    cost = _cost()
    entry = cost.get(entry_id)
    if entry is None:
        raise rules.entry_not_found(entry_id)
    corrections = cost.corrections(entry_id)
    now = rules.amount_now(entry, corrections)
    show = entry_viewer()
    return CostEntryDetails(
        entry=show(entry),
        corrections=[show(added) for added in corrections],
        amount_now=money(now) if now else None,
        exact_now=str(now) if now else None,
    )


@router.post("/entries/{entry_id}/corrections", status_code=201)
def correct_entry(entry_id: Id, body: CorrectionInput) -> CostEntryView:
    """Set the right amount. The ledger adds the difference as a new entry."""
    amount = pricing.Money.from_decimal(body.amount, body.currency)
    return entry_viewer()(_cost().correct(entry_id, amount, body.reason))


@router.get("/owners")
def list_owners(scope: BudgetScope) -> OwnerList:
    """List the projects, lines, agents or jobs that have costs, to choose from."""
    totals = _cost().totals(GroupBy(scope.value))
    name = names(registry.get(Projects), scope)
    return OwnerList(
        items=[CostOwner(id=row.key, label=name(row.key)) for row in totals.rows if row.key]
    )


@router.get("/budgets")
def list_budgets() -> BudgetList:
    """List every budget and where it stands."""
    return BudgetList(items=[_budget(*found) for found in _cost().all_budgets()])


@router.post("/budgets")
def set_budget(body: BudgetInput) -> BudgetView:
    """Create a budget, or change the one of the same owner, spending and period."""
    cost = _cost()
    saved = cost.set_budget(
        Budget(
            name=body.name.strip(),
            scope=body.scope,
            scope_id=body.scope_id.strip(),
            limit=pricing.Money.from_decimal(body.limit, body.currency),
            period=body.period,
            spending=body.spending,
            when_reached=body.when_reached,
            cheaper_model=body.cheaper_model or None,
            switch_at_percent=body.switch_at_percent,
        ),
        reason=body.reason,
    )
    states = cost.budgets(saved.scope, saved.scope_id)
    return next(_budget(budget, state) for budget, state in states if budget.id == saved.id)


@router.post("/budgets/{budget_id}/remove", status_code=204)
def remove_budget(budget_id: Id, body: BudgetRemoval) -> None:
    """Take a limit away."""
    _cost().remove_budget(budget_id, body.reason)


# --- Between the two ----------------------------------------------------------------------------------


def _cost() -> CostService:
    cost = registry.get(Cost)
    if not isinstance(cost, CostService):  # these routes exist only while this module is on
        raise TypeError("the ledger is played by a stand-in")
    return cost


_SCOPE_OF = {
    GroupBy.PROJECT: BudgetScope.PROJECT,
    GroupBy.LINE: BudgetScope.LINE,
}


def _total(row: TotalRow, name: Callable[[str | None], str]) -> CostTotal:
    return CostTotal(
        key=row.key,
        label=name(row.key),
        amounts=[money(amount) for amount in row.amounts],
        entries=row.entries,
        open_entries=row.open_entries,
        estimated_entries=row.estimated_entries,
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
        gpu_seconds=row.gpu_seconds,
    )


def _budget(budget: Budget, state: BudgetState) -> BudgetView:
    return BudgetView(
        id=state.id,
        name=budget.name,
        scope=budget.scope,
        scope_id=budget.scope_id,
        scope_label=names(registry.get(Projects), budget.scope)(budget.scope_id),
        spending=budget.spending,
        period=budget.period,
        limit=money(state.limit),
        spent=money(state.spent),
        held=money(state.held),
        left=money(state.left),
        percent_used=float(min(state.percent_used, Decimal(100_000))),
        open_entries=state.open_entries,
        when_reached=budget.when_reached,
        cheaper_model=budget.cheaper_model,
        switch_at_percent=budget.switch_at_percent,
    )
