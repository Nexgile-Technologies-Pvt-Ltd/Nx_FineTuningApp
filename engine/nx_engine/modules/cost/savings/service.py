"""Net savings of all model lines, month by month."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select

from nx_engine.contracts.cost import (
    BudgetScope,
    CostError,
    DeductionKind,
    NetSaving,
    SavingState,
)
from nx_engine.contracts.pricing import Money
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.router import MAX_LIMIT, DecisionEntry, DecisionFilter
from nx_engine.contracts.security import Audit, AuditCategory
from nx_engine.core import db

from ..finance.month import Month
from ..models import LiveTimeRow, SpreadRow
from ..names import CostOwner, names
from .read import FAILURES, Sources, read_facts
from .statement import LineMonth, work_out

USUAL_MONTHS = 12
"""Proposed, and the same as the time in which an estimate wants the cost back."""
MOST_MONTHS = 60


@dataclass(frozen=True, slots=True)
class LineInMonth:
    line: CostOwner
    project: CostOwner | None
    found: LineMonth


@dataclass(frozen=True, slots=True)
class SavingSum:
    """The sum of the lines with a number, in one currency."""

    lines: int
    old_cost: Money
    answers_cost: Money | None
    gross: Money
    deductions: tuple[tuple[DeductionKind, Money | None], ...]
    net: Money
    is_at_most: bool


@dataclass(frozen=True, slots=True)
class SavingsMonth:
    month: Month
    made_at: datetime
    is_over: bool
    spread_months: int
    lines: tuple[LineInMonth, ...]
    """A loss comes first, the largest at the top. Then what has no number, then the savings."""
    sums: tuple[SavingSum, ...]


class NetSavings:
    def __init__(
        self, projects: Projects, audit: Audit, sources: Sources, now: Callable[[], datetime]
    ) -> None:
        self._projects = projects
        self._audit = audit
        self._sources = sources
        self._now = now

    def of_line(self, line_id: str, month: Month) -> LineMonth:
        return self.line_in_month(line_id, month).found

    def line_in_month(self, line_id: str, month: Month) -> LineInMonth:
        now, project_of = self._check(month), self._project_of_lines()
        facts = read_facts(self._sources, month, now, self.spread(), project_of, only=line_id)
        return self._line(line_id, project_of.get(line_id), work_out(facts[line_id]))

    def of_month(self, month: Month) -> SavingsMonth:
        now, spread = self._check(month), self.spread()
        project_of = self._project_of_lines()
        facts = read_facts(self._sources, month, now, spread, project_of)
        found = [
            self._line(line_id, project_of.get(line_id), work_out(one))
            for line_id, one in facts.items()
        ]
        return SavingsMonth(
            month=month,
            made_at=now,
            is_over=now >= month.end,
            spread_months=spread,
            lines=tuple(sorted(found, key=_worst_first)),
            sums=add_up([it.found.saving for it in found]),
        )

    def _line(self, line_id: str, project: str | None, found: LineMonth) -> LineInMonth:
        name = names(self._projects, BudgetScope.PROJECT)
        return LineInMonth(
            self._line_owner(line_id),
            CostOwner(id=project, label=name(project)) if project else None,
            found,
        )

    def _line_owner(self, line_id: str) -> CostOwner:
        """A line that was deleted still has the name that it had while it was live."""
        name = names(self._projects, BudgetScope.LINE)(line_id)
        if name == line_id:
            with db.read_session() as session:
                name = (
                    session.scalar(
                        select(LiveTimeRow.line_name).where(LiveTimeRow.line_id == line_id).limit(1)
                    )
                    or line_id
                )
        return CostOwner(id=line_id, label=name)

    def failed_requests(
        self, line_id: str, month: Month, cursor: str | None, limit: int
    ) -> tuple[Sequence[DecisionEntry], str | None]:
        """The single requests behind the failed answers, as long as the log keeps them."""
        self._check(month)
        router = self._sources.router()
        if router is None:
            return (), None
        page = router.list_decisions(
            DecisionFilter(since=month.start, until=month.end, line_id=line_id, results=FAILURES),
            cursor=cursor,
            limit=min(limit, MAX_LIMIT),
        )
        return page.items, page.next_cursor

    # the time over which the cost of making a model is spread

    def spread(self) -> int:
        with db.read_session() as session:
            row = session.scalar(select(SpreadRow))
            return row.months if row else USUAL_MONTHS

    def set_spread(self, months: int) -> None:
        """It holds for every month and every line, also for the months that are over."""
        if not 1 <= months <= MOST_MONTHS:
            raise CostError(
                "spread_invalid",
                f"The cost of making a model cannot be spread over {months} months.",
                f"Enter a number from 1 to {MOST_MONTHS}. With 1, all of it counts in the month in "
                "which it was paid.",
            )
        with db.session() as session:
            row = session.scalar(select(SpreadRow))
            before = row.months if row else USUAL_MONTHS
            if months == before:
                return
            if row is None:
                session.add(SpreadRow(id="spread", months=months, changed_at=self._now()))
            else:
                row.months, row.changed_at = months, self._now()
            self._audit.record(
                "cost.spread_changed",
                "cost_spread",
                "spread",
                {"old_months": before, "new_months": months},
                category=AuditCategory.POLICY_CHANGE,
                session=session,
            )

    # inside

    def _check(self, month: Month) -> datetime:
        now = self._now()
        if now < month.start:
            raise CostError(
                "month_not_begun",
                f"{month.words} has not begun yet.",
                f"Choose {Month.of(now).words} or an earlier month.",
            )
        return now

    def _project_of_lines(self) -> dict[str, str | None]:
        return {
            line.id: project.id
            for project in self._projects.list_projects(include_archived=True)
            for line in self._projects.list_lines(project.id, include_archived=True)
        }


def _worst_first(one: LineInMonth) -> tuple[int, int, str, str]:
    net = one.found.saving.net
    if net is None:
        return 1, 0, one.line.label, one.line.id
    if net.total_picos < 0:
        return 0, net.total_picos, one.line.label, one.line.id
    return 2, -net.total_picos, one.line.label, one.line.id


def add_up(savings: Sequence[NetSaving]) -> tuple[SavingSum, ...]:
    """Sums of the rounded numbers, so that the rows on the screen add up to them. Currencies stay
    apart, and a line without a number is in no sum."""
    by_currency: dict[str, list[NetSaving]] = {}
    for one in savings:
        if one.state is SavingState.REPORTED and one.net is not None:
            by_currency.setdefault(one.net.currency, []).append(one)
    return tuple(_sum(code, by_currency[code]) for code in sorted(by_currency))


def _sum(currency: str, savings: Sequence[NetSaving]) -> SavingSum:
    def total(amounts: Sequence[Money | None]) -> Money:
        return sum((it for it in amounts if it is not None), start=Money.zero(currency))

    def known(amounts: Sequence[Money | None]) -> Money | None:
        """None when nobody knows any of them. That is not zero."""
        return None if all(it is None for it in amounts) else total(amounts)

    found: dict[DeductionKind, list[Money | None]] = {}
    for one in savings:
        for deduction in one.deductions:
            found.setdefault(deduction.kind, []).append(deduction.amount)
    return SavingSum(
        lines=len(savings),
        old_cost=total([it.old_cost for it in savings]),
        answers_cost=known([it.answers_cost for it in savings]),
        gross=total([it.gross for it in savings]),
        deductions=tuple((kind, known(found[kind])) for kind in DeductionKind if kind in found),
        net=total([it.net for it in savings]),
        is_at_most=any(it.is_at_most for it in savings),
    )
