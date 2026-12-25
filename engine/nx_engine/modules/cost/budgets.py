"""The budgets in the database: what is spent, what is held, and when to warn."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from nx_engine.contracts.cost import (
    Activity,
    Budget,
    BudgetPeriod,
    BudgetScope,
    BudgetState,
    CostScope,
    LedgerEntry,
    Spending,
    WhenReached,
)
from nx_engine.contracts.pricing import Money

from . import rules
from .ledger import read_row
from .models import BudgetRow, EntryRow, ReservationRow, SpentRow

ENTRY_COLUMN = {
    BudgetScope.PROJECT: EntryRow.project_id,
    BudgetScope.LINE: EntryRow.line_id,
    BudgetScope.JOB: EntryRow.job_id,
    BudgetScope.AGENT: EntryRow.agent_id,
}


@dataclass(frozen=True, slots=True)
class Alert:
    budget_id: str
    percent: int


def period_name(period: BudgetPeriod, at: datetime) -> str:
    return "total" if period is BudgetPeriod.TOTAL else f"{at.astimezone(UTC):%Y-%m}"


def read_budget(row: BudgetRow) -> Budget:
    return Budget(
        id=row.id,
        name=row.name,
        scope=BudgetScope(row.scope),
        scope_id=row.scope_id,
        limit=Money(row.limit_micros, row.currency),
        period=BudgetPeriod(row.period),
        spending=Spending(row.spending) if row.spending else None,
        when_reached=WhenReached(row.when_reached),
        cheaper_model=row.cheaper_model,
        switch_at_percent=row.switch_at_percent,
    )


def fill_row(row: BudgetRow, budget: Budget, now: datetime) -> None:
    row.name = budget.name
    row.scope = budget.scope.value
    row.scope_id = budget.scope_id
    row.spending = budget.spending.value if budget.spending else ""
    row.period = budget.period.value
    row.limit_micros = budget.limit.micros
    row.currency = budget.limit.currency
    row.when_reached = budget.when_reached.value
    row.cheaper_model = budget.cheaper_model
    row.switch_at_percent = budget.switch_at_percent
    row.changed_at = now


def same_budget(session: Session, budget: Budget) -> BudgetRow | None:
    scope, scope_id, spending, period = rules.budget_identity(budget)
    return session.scalar(
        select(BudgetRow).where(
            BudgetRow.scope == scope,
            BudgetRow.scope_id == scope_id,
            BudgetRow.spending == (spending or ""),
            BudgetRow.period == period,
        )
    )


def budgets_for(session: Session, scope: CostScope, *, lock: bool = False) -> list[BudgetRow]:
    """The budgets that cover this spending."""
    owners = {
        BudgetScope.PROJECT: scope.project_id,
        BudgetScope.LINE: scope.line_id,
        BudgetScope.JOB: scope.job_id,
        BudgetScope.AGENT: scope.agent_id,
    }
    ids = [owner for owner in owners.values() if owner is not None]
    if not ids:
        return []
    query = select(BudgetRow).where(BudgetRow.scope_id.in_(ids)).order_by(BudgetRow.id)
    if lock:
        # on PostgreSQL this lets only one request at a time decide about a budget
        query = query.with_for_update()
    return [row for row in session.scalars(query) if rules.applies(read_budget(row), scope)]


def state(session: Session, row: BudgetRow, now: datetime, engine_run: str) -> BudgetState:
    budget = read_budget(row)
    spent = session.get(SpentRow, (row.id, period_name(budget.period, now)))
    return BudgetState(
        id=row.id,
        name=row.name,
        limit=budget.limit,
        spent=_money(spent, row.currency),
        held=_held(session, budget, now, engine_run),
        open_entries=spent.open_entries if spent else 0,
    )


def standing(session: Session, row: BudgetRow, now: datetime, engine_run: str) -> rules.Standing:
    where = state(session, row, now, engine_run)
    lowered = row.lowered_below_spent and rules.is_below_spent(where)
    return rules.Standing(read_budget(row), where, lowered)


def _money(spent: SpentRow | None, currency: str) -> Money:
    return Money(spent.micros, currency, spent.picos) if spent else Money.zero(currency)


def _held(session: Session, budget: Budget, now: datetime, engine_run: str) -> Money:
    query = select(ReservationRow).where(
        ReservationRow.freed_at.is_(None),
        ReservationRow.engine_run == engine_run,
        ReservationRow.currency == budget.limit.currency,
    )
    start = rules.period_start(budget.period, now)
    if start is not None:
        query = query.where(ReservationRow.created_at >= start)
    held = Money.zero(budget.limit.currency)
    for row in session.scalars(query):
        if rules.applies(budget, reserved_scope(row)):
            held += Money(row.amount_micros, row.currency, row.amount_picos)
    return held


def reserved_scope(row: ReservationRow) -> CostScope:
    return CostScope(
        activity=Activity(row.activity),
        project_id=row.project_id,
        line_id=row.line_id,
        job_id=row.job_id,
        agent_id=row.agent_id,
    )


def fill_reservation(
    row: ReservationRow, scope: CostScope, held: Money, now: datetime, engine_run: str
) -> None:
    row.activity = scope.activity.value
    row.project_id = scope.project_id
    row.line_id = scope.line_id
    row.job_id = scope.job_id
    row.agent_id = scope.agent_id
    row.amount_micros = held.micros
    row.amount_picos = held.picos
    row.currency = held.currency
    row.created_at = now
    row.freed_at = None
    row.engine_run = engine_run


# --------------------------------------------------------------------------- spending


def count_entry(
    session: Session, entry: LedgerEntry, *, closes: LedgerEntry | None = None
) -> list[Alert]:
    """Add a new entry to every budget that covers it, in the month in which it occurred.

    ``closes`` is the open entry that this one gives an amount to.
    """
    alerts: list[Alert] = []
    for row in budgets_for(session, entry.entry.scope, lock=True):
        budget = read_budget(row)
        spent = _spent_row(session, budget, entry.entry.occurred_at)
        if entry.amount is None:
            spent.open_entries += 1
        elif closes is not None:
            spent.open_entries -= 1
        if entry.amount is not None and entry.amount.currency == row.currency:
            total = _money(spent, row.currency) + entry.amount
            spent.micros, spent.picos = total.micros, total.picos
        alerts += _new_alerts(row, spent)
    return alerts


def owner(session: Session, row: BudgetRow) -> CostScope:
    """Whom a budget belongs to. A job belongs to the project and line of its costs. An agent can
    work for more than one project, so nothing is said about it."""
    scope = CostScope(activity=Activity.SERVING)
    match BudgetScope(row.scope):
        case BudgetScope.PROJECT:
            return replace(scope, project_id=row.scope_id)
        case BudgetScope.LINE:
            return replace(scope, line_id=row.scope_id)
        case BudgetScope.JOB:
            of_the_job = EntryRow.job_id == row.scope_id, EntryRow.project_id.is_not(None)
            query = select(EntryRow).where(*of_the_job).order_by(EntryRow.id.desc())
            entry = session.scalar(query.limit(1))
            if entry is None:
                return scope
            return replace(scope, project_id=entry.project_id, line_id=entry.line_id)
        case BudgetScope.AGENT:
            return scope


def _spent_row(session: Session, budget: Budget, at: datetime) -> SpentRow:
    assert budget.id is not None
    name = period_name(budget.period, at)
    row = session.get(SpentRow, (budget.id, name))
    if row is None:
        row = SpentRow(
            budget_id=budget.id,
            period_start=name,
            micros=0,
            picos=0,
            open_entries=0,
            alerted_percent=0,
        )
        session.add(row)
    return row


def _new_alerts(row: BudgetRow, spent: SpentRow) -> list[Alert]:
    reached = rules.percents_reached(
        _money(spent, row.currency), Money(row.limit_micros, row.currency)
    )
    new = [Alert(row.id, percent) for percent in reached if percent > spent.alerted_percent]
    # after a higher limit or a correction, a share that is reached again is worth a new alert
    spent.alerted_percent = max(reached, default=0)
    return new


def remove(session: Session, row: BudgetRow) -> None:
    session.execute(delete(SpentRow).where(SpentRow.budget_id == row.id))
    session.delete(row)


def recount(session: Session, row: BudgetRow) -> list[Alert]:
    """Work out the sums of a budget from the ledger itself, after it was created or changed."""
    budget = read_budget(row)
    old = {
        spent.period_start: spent
        for spent in session.scalars(select(SpentRow).where(SpentRow.budget_id == row.id))
    }
    query = select(EntryRow).where(ENTRY_COLUMN[budget.scope] == budget.scope_id)
    groups: dict[str, list[LedgerEntry]] = {}
    for found in session.scalars(query.execution_options(yield_per=1_000)):
        entry = read_row(found)
        if rules.applies(budget, entry.entry.scope):
            name = period_name(budget.period, entry.entry.occurred_at)
            groups.setdefault(name, []).append(entry)
    alerts: list[Alert] = []
    for name in sorted(old.keys() | groups.keys()):
        entries: Sequence[LedgerEntry] = groups.get(name, ())
        total = rules.add_up(None, entries)
        spent = old.get(name) or SpentRow(budget_id=row.id, period_start=name, alerted_percent=0)
        amount = total.amount(row.currency)
        spent.micros, spent.picos = amount.micros, amount.picos
        spent.open_entries = total.open_entries
        session.add(spent)
        alerts += _new_alerts(row, spent)
    return alerts
