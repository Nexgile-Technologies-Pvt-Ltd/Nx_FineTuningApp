"""The ledger and the budgets. It follows ``nx_engine.contracts.cost.Cost``."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from nx_engine.contracts.cost import (
    BUDGET_ALERT,
    ENTRY_RECORDED,
    Basis,
    Budget,
    BudgetAction,
    BudgetDecision,
    BudgetScope,
    BudgetState,
    Cost,
    CostEntry,
    CostFilter,
    CostScope,
    EntryPage,
    GpuTime,
    GroupBy,
    LedgerEntry,
    NetSaving,
    Receipt,
    Reservation,
    Totals,
)
from nx_engine.contracts.fit import Fit
from nx_engine.contracts.pricing import PRICES_CHANGED, Money, Pricing
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import TOPIC_STATUS_CHANGED, Registry
from nx_engine.contracts.router import Router
from nx_engine.contracts.security import Audit, AuditCategory, Security
from nx_engine.core import db, events, registry
from nx_engine.core.errors import NotAvailableError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now

from . import budgets, gpu_time, ledger, rules, sums
from .finance.live import LiveTimes
from .finance.month import Month
from .finance.service import Finance
from .line import CostOfALine
from .models import BudgetRow, EntryRow, ReservationRow
from .savings.read import Sources
from .savings.service import NetSavings

type Publish = Callable[[str, dict[str, Any]], None]

log = logging.getLogger(__name__)


CANNOT_READ = (SQLAlchemyError, NotAvailableError)


_stop_listening: list[Callable[[], None]] = []


def create() -> CostService:
    """Return the implementation of this module's contract. The registry calls this once."""
    return CostService(
        registry.get(Pricing),
        registry.get(Projects),
        registry.get(Security).audit,
        publish=events.publish,
        sources=Sources(
            fit=lambda: _real("fit", Fit),
            router=lambda: _real("router", Router),
            versions=lambda: _real("registry", Registry),
        ),
    )


def _real[C](module: str, contract: type[C]) -> C | None:
    """Another module, unless it is off or played by a stand-in. What finance gets is never made
    up. ``fit`` and ``router`` use this module themselves, so they are asked for only when they are
    needed, and are not in `module.toml`."""
    active = registry.current()
    return active.get(contract) if active.source(module) == "real" else None


NOTHING_ELSE = Sources(fit=lambda: None, router=lambda: None, versions=lambda: None)


def start() -> None:
    """The engine calls this when the workspace is open."""
    cost = registry.get(Cost)
    if not isinstance(cost, CostService):
        return
    registry.get(Projects).register(CostOfALine(cost))
    live, keeper = cost.finance.live, sums.Keeper(utc_now)
    _stop_listening[:] = [
        events.subscribe(PRICES_CHANGED, cost.on_events),
        events.subscribe(TOPIC_STATUS_CHANGED, live.on_events),
        keeper.stop,
    ]
    keeper.start()
    try:
        live.catch_up()
    except Exception:  # the ledger and the budgets work without it, and closing a month tries again
        log.exception("What is live could not be compared with the model registry")


def stop() -> None:
    while _stop_listening:
        _stop_listening.pop()()


class CostService:
    """Every change is one database transaction. Asking for money and holding it is one too."""

    is_sample_data = False

    def __init__(
        self,
        pricing: Pricing,
        projects: Projects,
        audit: Audit,
        now: Callable[[], datetime] = utc_now,
        new_id: Callable[[], str] = new_id,
        publish: Publish = lambda topic, data: None,
        sources: Sources = NOTHING_ELSE,
    ) -> None:
        self._pricing = pricing
        self._projects = projects
        self._audit = audit
        self._now = now
        self._new_id = new_id
        self._publish = publish
        self._engine_run = new_id()
        self.finance = Finance(projects, audit, LiveTimes(projects, sources.versions), now)
        self.net_savings = NetSavings(projects, audit, sources, now)

    # the ledger

    def record(self, entry: CostEntry) -> Receipt:
        with self._changes() as change:
            return self._record(change, entry)

    def record_gpu_time(self, time: GpuTime) -> tuple[Receipt, ...]:
        with self._changes() as change:
            return tuple(self._record(change, entry) for entry in gpu_time.entries_of(time))

    def savings(self, line_id: str, month: str) -> NetSaving:
        return self.net_savings.of_line(line_id, Month.read(month)).saving

    def correct(self, entry_id: str, amount: Money, reason: str) -> LedgerEntry:
        with self._changes() as change:
            row = change.session.scalar(select(EntryRow).where(EntryRow.id == entry_id))
            if row is None or row.corrects:
                raise rules.entry_not_found(entry_id)
            earlier = ledger.corrections_of(change.session, entry_id)
            difference = rules.difference(
                ledger.read_row(row), [ledger.read_amount(e) for e in earlier], amount, reason
            )
            use = rules.PricedUse(difference, Basis.MEASURED, None, (reason.strip(),))
            added = self._add_correction(change, row, use, was_open=not _known(row, earlier))
            self._audit.record(
                "cost.entry_corrected",
                "cost_entry",
                entry_id,
                {
                    "reason": reason.strip()[:300],
                    "difference": difference.show(),
                    "correction": added.id,
                },
                project_id=row.project_id,
                session=change.session,
            )
            return added

    def reprice(self, item: str, path: str) -> int:
        """A price changed: add the difference for every entry that it touches.

        The first entries stay as they are, so the old total can still be shown with ``known_at``.
        """
        count = 0
        with self._changes() as change:
            for rows in ledger.entries_at_a_price(change.session, item, path):
                for row in rows:
                    earlier = ledger.corrections_of(change.session, row.id)
                    found = ledger.new_price(row, earlier, self._pricing)
                    if found is None:
                        continue
                    use, difference = found
                    note = (
                        "The price became known."
                        if not _known(row, earlier)
                        else "The price in the price book was corrected."
                    )
                    use = replace(use, amount=difference, notes=(note, *use.notes))
                    self._add_correction(change, row, use, was_open=not _known(row, earlier))
                    count += 1
            if count:
                self._audit.record(
                    "cost.entries_repriced",
                    "price",
                    item[:200],
                    {"path": path, "entry_count": count},
                    category=AuditCategory.SYSTEM,
                    session=change.session,
                )
        return count

    def on_prices_changed(self, data: dict[str, Any]) -> None:
        """Listens to ``pricing.prices_changed``."""
        price = self._pricing.get(str(data["price_id"]))
        if price is not None:
            item = getattr(price, "model", None) or getattr(price, "gpu", "")
            self.reprice(item, str(price.path))

    def on_events(self, group: Sequence[events.Event]) -> None:
        """One price that fails here does not hold up the others."""
        for event in group:
            try:
                self.on_prices_changed(event.data)
            except Exception:
                log.exception("The costs at the price %s are not up to date", event.data)

    def get(self, entry_id: str) -> LedgerEntry | None:
        with db.read_session() as session:
            row = session.scalar(select(EntryRow).where(EntryRow.id == entry_id))
            return ledger.read_row(row) if row else None

    def corrections(self, entry_id: str) -> tuple[LedgerEntry, ...]:
        """What was added later to put this entry right, in order."""
        with db.read_session() as session:
            return tuple(ledger.read_row(row) for row in ledger.corrections_of(session, entry_id))

    def entries(
        self, filter: CostFilter | None = None, *, cursor: str | None = None, limit: int = 50
    ) -> EntryPage:
        with db.read_session() as session:
            return ledger.read_page(session, filter, cursor, limit)

    def totals(self, group_by: GroupBy, filter: CostFilter | None = None) -> Totals:
        with db.read_session() as session:
            return ledger.read_totals(session, group_by, filter)

    # the budgets

    def check_budget(
        self,
        scope: CostScope,
        amount: Money | None,
        *,
        model: str | None = None,
        running: bool = False,
    ) -> BudgetDecision:
        try:
            with db.read_session() as session:
                return self._decide(session, scope, amount, model, running)
        except CANNOT_READ:
            return self._unreadable(amount, model, running)

    def reserve(
        self,
        scope: CostScope,
        amount: Money | None,
        *,
        key: str,
        model: str | None = None,
        running: bool = False,
    ) -> Reservation:
        try:
            with self._changes() as change:
                return self._reserve(change.session, scope, amount, key, model, running)
        except CANNOT_READ:
            return Reservation(self._unreadable(amount, model, running))

    def settle(self, reservation_id: str, entry: CostEntry) -> Receipt:
        with self._changes() as change:
            held = self._reservation(change.session, reservation_id)
            receipt = self._record(change, entry)
            _free(held, self._now())
            return receipt

    def release(self, reservation_id: str) -> None:
        with self._changes() as change:
            _free(self._reservation(change.session, reservation_id), self._now())

    def set_budget(self, budget: Budget, *, reason: str = "") -> Budget:
        now = self._now()
        with self._changes() as change:
            session = change.session
            row = budgets.same_budget(session, budget)
            old = budgets.read_budget(row) if row else None
            rules.check_new_budget(budget, old, reason)
            if row is None:
                row = BudgetRow(id=self._new_id(), created_at=now, lowered_below_spent=False)
                session.add(row)
            budgets.fill_row(row, budget, now)
            session.flush()
            change.alerts += budgets.recount(session, row)
            session.flush()
            saved = budgets.read_budget(row)
            row.lowered_below_spent = old is not None and rules.is_below_spent(
                budgets.state(session, row, now, self._engine_run)
            )
            self._audit.record(
                "cost.budget_changed" if old else "cost.budget_created",
                "budget",
                row.id,
                {
                    "name": saved.name[:300],
                    "scope": saved.scope.value,
                    "scope_id": saved.scope_id,
                    "old_limit": old.limit.show() if old else None,
                    "new_limit": saved.limit.show(),
                    "reason": reason.strip()[:300] or None,
                },
                category=AuditCategory.POLICY_CHANGE,
                session=session,
            )
            return saved

    def budgets(self, scope: BudgetScope, scope_id: str) -> tuple[tuple[Budget, BudgetState], ...]:
        query = (
            select(BudgetRow)
            .where(BudgetRow.scope == scope.value, BudgetRow.scope_id == scope_id)
            .order_by(BudgetRow.id)
        )
        with db.read_session() as session:
            return tuple(self._standing(session, row) for row in session.scalars(query).all())

    def budget(self, budget_id: str) -> tuple[Budget, BudgetState] | None:
        with db.read_session() as session:
            row = session.get(BudgetRow, budget_id)
            return self._standing(session, row) if row else None

    def all_budgets(self) -> tuple[tuple[Budget, BudgetState], ...]:
        """Every budget and where it stands, for the screen."""
        with db.read_session() as session:
            rows = session.scalars(select(BudgetRow).order_by(BudgetRow.name, BudgetRow.id)).all()
            return tuple(self._standing(session, row) for row in rows)

    def remove_budget(self, budget_id: str, reason: str) -> None:
        """Take a limit away. Like raising it, this needs a reason and is logged."""
        if not reason.strip():
            raise rules.removal_needs_reason()
        with self._changes() as change:
            row = change.session.get(BudgetRow, budget_id)
            if row is None:
                raise rules.budget_not_found(budget_id)
            budget = budgets.read_budget(row)
            budgets.remove(change.session, row)
            self._audit.record(
                "cost.budget_removed",
                "budget",
                budget_id,
                {
                    "name": budget.name[:300],
                    "scope": budget.scope.value,
                    "scope_id": budget.scope_id,
                    "old_limit": budget.limit.show(),
                    "reason": reason.strip()[:300],
                },
                category=AuditCategory.POLICY_CHANGE,
                session=change.session,
            )

    # inside

    def _standing(self, session: Session, row: BudgetRow) -> tuple[Budget, BudgetState]:
        state = budgets.state(session, row, self._now(), self._engine_run)
        return budgets.read_budget(row), state

    @contextmanager
    def _changes(self) -> Iterator[_Change]:
        """One transaction. Events go out after it is saved, and never when it failed."""
        with db.session() as session:
            change = _Change(session)
            yield change
        for entry_id in change.recorded:
            self._publish(ENTRY_RECORDED, {"entry_id": entry_id})
        for alert in change.alerts:
            about = {"budget_id": alert.budget_id, "percent": alert.percent}
            self._publish(BUDGET_ALERT, about | self._owner_of(alert.budget_id))

    def _owner_of(self, budget_id: str) -> dict[str, str]:
        """The project and the model line of a budget, as far as they are known. The team server
        shows an alert to the people of its project, so an unknown one must not be there as None."""
        with db.read_session() as session:
            row = session.get(BudgetRow, budget_id)
            if row is None:
                return {}  # removed since
            scope = budgets.owner(session, row)
        scope = ledger.with_owner(scope, self._projects)
        known = {"project_id": scope.project_id, "line_id": scope.line_id}
        return {name: owner for name, owner in known.items() if owner is not None}

    def _record(self, change: _Change, entry: CostEntry) -> Receipt:
        rules.check_entry(entry)
        sent = ledger.digest(entry)
        known = change.session.scalar(
            select(EntryRow).where(EntryRow.key == entry.key, EntryRow.corrects.is_(None))
        )
        if known is not None:
            if known.digest != sent:
                raise rules.key_reused(entry.key)
            return Receipt(ledger.read_row(known), already_recorded=True)
        use = rules.work_out_amount(entry, self._pricing)
        row = ledger.write_row(
            replace(entry, scope=ledger.with_owner(entry.scope, self._projects)),
            use,
            entry_id=self._new_id(),
            recorded_at=self._now(),
            sent_digest=sent,
        )
        return Receipt(self._add(change, row), already_recorded=False)

    def _add_correction(
        self, change: _Change, row: EntryRow, use: rules.PricedUse, *, was_open: bool
    ) -> LedgerEntry:
        correction = ledger.write_row(
            ledger.read_entry(row),
            use,
            entry_id=self._new_id(),
            recorded_at=self._now(),
            sent_digest=row.digest,
            corrects=row.id,
        )
        return self._add(change, correction, closes=ledger.read_row(row) if was_open else None)

    def _add(
        self, change: _Change, row: EntryRow, *, closes: LedgerEntry | None = None
    ) -> LedgerEntry:
        change.session.add(row)
        change.session.flush()
        entry = ledger.read_row(row)
        change.recorded.append(entry.id)
        change.alerts += budgets.count_entry(change.session, entry, closes=closes)
        return entry

    def _decide(
        self,
        session: Session,
        scope: CostScope,
        amount: Money | None,
        model: str | None,
        running: bool,
        *,
        lock: bool = False,
    ) -> BudgetDecision:
        now = self._now()
        scope = ledger.with_owner(scope, self._projects)
        standings = [
            budgets.standing(session, row, now, self._engine_run)
            for row in budgets.budgets_for(session, scope, lock=lock)
        ]
        return rules.decide(standings, amount, model, running)

    def _reserve(
        self,
        session: Session,
        scope: CostScope,
        amount: Money | None,
        key: str,
        model: str | None,
        running: bool,
    ) -> Reservation:
        row = session.scalar(select(ReservationRow).where(ReservationRow.key == key))
        if row is not None and row.freed_at is None and row.engine_run == self._engine_run:
            held = Money(row.amount_micros, row.currency, row.amount_picos)
            return Reservation(BudgetDecision(action=BudgetAction.GO_ON), row.id, held)
        scope = ledger.with_owner(scope, self._projects)
        decision = self._decide(session, scope, amount, model, running, lock=True)
        if not decision.allowed:
            return Reservation(decision)
        # an unknown price is only allowed where no budget applies, so there is nothing to hold
        held = amount or Money.zero("USD")
        if row is None:
            row = ReservationRow(id=self._new_id(), key=key)
            session.add(row)
        budgets.fill_reservation(row, scope, held, self._now(), self._engine_run)
        return Reservation(decision, row.id, held)

    def _reservation(self, session: Session, reservation_id: str) -> ReservationRow:
        row = session.get(ReservationRow, reservation_id)
        if row is None:
            raise rules.reservation_not_found(reservation_id)
        return row

    def _unreadable(self, amount: Money | None, model: str | None, running: bool) -> BudgetDecision:
        log.exception("The cost ledger cannot be read")
        if amount is not None and amount.total_picos == 0:
            return rules.decide([], amount, model, running)
        return rules.LEDGER_UNREADABLE


class _Change:
    """What one transaction did, to tell the others afterwards."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.recorded: list[str] = []
        self.alerts: list[budgets.Alert] = []


def _known(row: EntryRow, corrections: Any) -> bool:
    return row.amount_micros is not None or any(c.amount_micros is not None for c in corrections)


def _free(row: ReservationRow, now: datetime) -> None:
    if row.freed_at is None:
        row.freed_at = now
