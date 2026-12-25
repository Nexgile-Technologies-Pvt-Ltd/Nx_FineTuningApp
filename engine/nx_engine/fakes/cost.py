"""A stand-in for the ``cost`` module. It keeps everything in memory and forgets it afterwards.

It follows the real rules, so that a budget really stops your code in a test:

    from nx_engine.fakes.cost import FakeCost

    cost = FakeCost()                    # no budgets: everything is allowed
    cost = FakeCost(with_samples=True)   # made-up entries and one made-up budget
    cost.readable = False                # the ledger cannot be read: paid work is refused

``savings`` gives a made-up saving for every line and month, except for ``NO_BASELINE_LINE``.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from nx_engine.contracts.cost import (
    THIS_COMPUTER,
    Activity,
    Basis,
    Budget,
    BudgetDecision,
    BudgetPeriod,
    BudgetScope,
    BudgetState,
    CostEntry,
    CostFilter,
    CostScope,
    CostSource,
    Deduction,
    DeductionKind,
    EntryPage,
    GpuTime,
    GroupBy,
    LedgerEntry,
    NetSaving,
    Receipt,
    Reservation,
    SavingState,
    SourceKind,
    Totals,
)
from nx_engine.contracts.pricing import GpuUsage, Money, Pricing, TokenUsage
from nx_engine.fakes.pricing import (
    SAMPLE_DIRECT,
    SAMPLE_GPU,
    SAMPLE_LARGE,
    SAMPLE_NOW,
    SAMPLE_OPEN,
    SAMPLE_OWN_GPU,
    SAMPLE_SMALL,
    SAMPLE_UNPRICED,
    FakePricing,
)
from nx_engine.modules.cost import gpu_time, rules

IS_FAKE = True

SAMPLE_PROJECT = "01900000-0000-7000-8000-000000000001"  # the same as in the projects stand-in
SAMPLE_LINE = "01900000-0000-7000-8000-000000000011"
NO_BASELINE_LINE = "01900000-0000-7000-8000-000000000099"  # `NEW_LINE_ID` in the stand-in of fit


@dataclass
class _Held:
    scope: CostScope
    amount: Money
    reservation: Reservation
    at: datetime
    free: bool = False


class FakeCost:
    is_sample_data = True

    def __init__(
        self,
        pricing: Pricing | None = None,
        now: Callable[[], datetime] = lambda: SAMPLE_NOW,
        with_samples: bool = False,
    ) -> None:
        self.readable = True
        self._pricing = pricing or FakePricing()
        self._now = now
        self._entries: list[LedgerEntry] = []
        self._budgets: dict[str, Budget] = {}
        self._lowered: set[str] = set()
        self._held: dict[str, _Held] = {}
        self._by_key: dict[str, str] = {}
        self._numbers = itertools.count(1)
        if with_samples:
            self._add_samples()

    # entries

    def record(self, entry: CostEntry) -> Receipt:
        for known in self._entries:
            if known.corrects is None and known.entry.key == entry.key:
                if known.entry != entry:
                    raise rules.key_reused(entry.key)
                return Receipt(known, already_recorded=True)
        rules.check_entry(entry)
        use = rules.work_out_amount(entry, self._pricing)
        return Receipt(self._add(entry, use.amount, use.basis, use.price_id, use.notes), False)

    def record_gpu_time(self, time: GpuTime) -> tuple[Receipt, ...]:
        return tuple(self.record(entry) for entry in gpu_time.entries_of(time))

    def savings(self, line_id: str, month: str) -> NetSaving:
        if line_id == NO_BASELINE_LINE:
            return NetSaving(
                line_id=line_id,
                month=month,
                state=SavingState.NO_BASELINE,
                reason="Sample: nobody has frozen what this work cost before.",
                next_step="Freeze a baseline.",
            )

        def usd(units: int) -> Money:
            return Money(units * 1_000_000, "USD")

        parts = (
            (DeductionKind.TRAINING, 100),
            (DeductionKind.IDLE_GPUS, 80),
            (DeductionKind.FAILED_ANSWERS, 5),
            (DeductionKind.LOST_CACHE, 15),
        )
        return NetSaving(
            line_id=line_id,
            month=month,
            state=SavingState.REPORTED,
            reason="Sample: the tuned model saved 300.00 USD after all costs.",
            requests=40_000,
            old_cost=usd(800),
            answers_cost=usd(300),
            gross=usd(500),
            deductions=tuple(
                Deduction(kind=kind, amount=usd(units), detail="Sample") for kind, units in parts
            ),
            net=usd(300),
        )

    def correct(self, entry_id: str, amount: Money, reason: str) -> LedgerEntry:
        original = self.get(entry_id)
        if original is None or original.corrects:
            raise rules.entry_not_found(entry_id)
        earlier = [e.amount for e in self._entries if e.corrects == entry_id]
        difference = rules.difference(original, earlier, amount, reason)
        return self._add(
            original.entry, difference, Basis.MEASURED, None, (reason.strip(),), original.id
        )

    def get(self, entry_id: str) -> LedgerEntry | None:
        return next((entry for entry in self._entries if entry.id == entry_id), None)

    def entries(
        self, filter: CostFilter | None = None, *, cursor: str | None = None, limit: int = 50
    ) -> EntryPage:
        after = rules.read_cursor(cursor, limit)
        found = [e for e in self._matching(filter) if e.sequence > after]
        page = tuple(found[:limit])
        return EntryPage(page, str(page[-1].sequence) if len(found) > limit else None)

    def totals(self, group_by: GroupBy, filter: CostFilter | None = None) -> Totals:
        return rules.group(group_by, self._matching(filter))

    # budgets

    def check_budget(
        self,
        scope: CostScope,
        amount: Money | None,
        *,
        model: str | None = None,
        running: bool = False,
    ) -> BudgetDecision:
        if not self.readable:
            free = amount is not None and amount.total_picos == 0
            return rules.decide([], amount, model, running) if free else rules.LEDGER_UNREADABLE
        standings = [
            rules.Standing(budget, self._state(budget), budget_id in self._lowered)
            for budget_id, budget in self._budgets.items()
            if rules.applies(budget, scope)
        ]
        return rules.decide(standings, amount, model, running)

    def reserve(
        self,
        scope: CostScope,
        amount: Money | None,
        *,
        key: str,
        model: str | None = None,
        running: bool = False,
    ) -> Reservation:
        known = self._held.get(self._by_key.get(key, ""))
        if known is not None and not known.free:
            return known.reservation
        decision = self.check_budget(scope, amount, model=model, running=running)
        if not decision.allowed:
            return Reservation(decision)
        # an unknown price is only allowed where no budget applies, so there is nothing to hold
        held = amount or Money.zero("USD")
        reservation = Reservation(decision, self._new_id(), held)
        assert reservation.id is not None
        self._held[reservation.id] = _Held(scope, held, reservation, self._now())
        self._by_key[key] = reservation.id
        return reservation

    def settle(self, reservation_id: str, entry: CostEntry) -> Receipt:
        if reservation_id not in self._held:
            raise rules.reservation_not_found(reservation_id)
        receipt = self.record(entry)
        self.release(reservation_id)
        return receipt

    def release(self, reservation_id: str) -> None:
        if reservation_id not in self._held:
            raise rules.reservation_not_found(reservation_id)
        self._held[reservation_id].free = True

    def set_budget(self, budget: Budget, *, reason: str = "") -> Budget:
        same = rules.budget_identity(budget)
        old = next((b for b in self._budgets.values() if rules.budget_identity(b) == same), None)
        rules.check_new_budget(budget, old, reason)
        saved = replace(budget, id=old.id if old else self._new_id())
        assert saved.id is not None
        self._budgets[saved.id] = saved
        self._lowered.discard(saved.id)
        if old and rules.is_below_spent(self._state(saved)):
            self._lowered.add(saved.id)
        return saved

    def budgets(self, scope: BudgetScope, scope_id: str) -> tuple[tuple[Budget, BudgetState], ...]:
        return tuple(
            (budget, self._state(budget))
            for budget in self._budgets.values()
            if budget.scope is scope and budget.scope_id == scope_id
        )

    def budget(self, budget_id: str) -> tuple[Budget, BudgetState] | None:
        found = self._budgets.get(budget_id)
        return (found, self._state(found)) if found else None

    # inside

    def _new_id(self) -> str:
        return f"01900000-0000-7000-8000-0000007{next(self._numbers):05d}"

    def _add(
        self,
        entry: CostEntry,
        amount: Money | None,
        basis: Basis,
        price_id: str | None,
        notes: tuple[str, ...],
        corrects: str | None = None,
    ) -> LedgerEntry:
        added = LedgerEntry(
            id=self._new_id(),
            sequence=len(self._entries) + 1,
            recorded_at=self._now(),
            entry=entry,
            basis=basis,
            amount=amount,
            price_id=price_id,
            notes=notes,
            corrects=corrects,
        )
        self._entries.append(added)
        return added

    def _matching(self, filter: CostFilter | None) -> list[LedgerEntry]:
        chosen = filter or CostFilter()
        found = [entry for entry in self._entries if rules.matches(entry, chosen)]
        return rules.still_open(found) if chosen.open_only else found

    def _state(self, budget: Budget) -> BudgetState:
        start = rules.period_start(budget.period, self._now())
        spent = [
            entry
            for entry in self._entries
            if rules.applies(budget, entry.entry.scope)
            and (start is None or entry.entry.occurred_at >= start)
        ]
        held = [
            hold.amount
            for hold in self._held.values()
            if not hold.free
            and rules.applies(budget, hold.scope)
            and (start is None or hold.at >= start)
        ]
        return rules.state_of(budget, spent, held)

    def _add_samples(self) -> None:
        """Three weeks of made-up work in one made-up model line."""
        training = CostScope(
            activity=Activity.TRAINING,
            project_id=SAMPLE_PROJECT,
            line_id=SAMPLE_LINE,
            job_id="sample-training-job",
            business_unit="Sample Insurance",
            cost_centre="CC-0000",
        )
        tokens = TokenUsage(12_000_000, 3_000_000, requests=4_000)
        rows = (
            ("sample-1", 2, Activity.SERVING, SAMPLE_LARGE, SAMPLE_DIRECT, tokens),
            ("sample-2", 9, Activity.GENERATION, SAMPLE_OPEN, SAMPLE_DIRECT, tokens),
            ("sample-3", 12, Activity.TRAINING, SAMPLE_GPU, SAMPLE_OWN_GPU, GpuUsage(2, 9_000)),
            ("sample-4", 15, Activity.EVALUATION, SAMPLE_SMALL, SAMPLE_DIRECT, tokens),
            ("sample-5", 16, Activity.SERVING, SAMPLE_UNPRICED, SAMPLE_DIRECT, tokens),
            ("sample-6", 18, Activity.TRAINING, SAMPLE_GPU, THIS_COMPUTER, GpuUsage(1, 5_400)),
        )
        for key, day, activity, item, path, usage in rows:
            self.record(
                CostEntry(
                    key=key,
                    occurred_at=datetime(2026, 12, day, 10, 0, tzinfo=UTC),
                    scope=replace(training, activity=activity, job_id=f"{key}-job"),
                    source=CostSource(SourceKind.JOB, f"{key}-job"),
                    item=item,
                    path=path,
                    usage=usage,
                    note="Made-up sample entry",
                )
            )
        self.set_budget(
            Budget(
                name="Sample budget",
                scope=BudgetScope.PROJECT,
                scope_id=SAMPLE_PROJECT,
                limit=Money(500_000_000, "USD"),
                period=BudgetPeriod.MONTH,
            )
        )
