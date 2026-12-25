"""What the ``cost`` module offers the other modules: one ledger and the budgets.

Owner: dev6. Import from here only, never from ``nx_engine.modules.cost``.

**Nobody else calculates a cost.** Send what was used, and the ledger works out the amount from the
price book. For every paid piece of work, take three steps::

    held = cost.reserve(scope, upper_estimate, key=call_id)   # 1. ask first, and hold the money
    if not held.decision.allowed:
        stop, and show held.decision.reason and held.decision.next_step
    ...                                                       # 2. do the work
    cost.settle(held.id, entry)                               # 3. record what it really cost
    # or cost.release(held.id) when nothing was used

A long run does this again and again, for the next few minutes each time. When the answer is no, it
saves a checkpoint and then stops.

A server that answers with a tuned model costs money while it waits, too. Send its GPU time with
``record_gpu_time``, at least once an hour. The ledger splits it between the model lines on it.

``savings(line_id, month)`` says what a tuned model saved after everything that it cost.

Work that fails or is cancelled halfway still records what it used up to then.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol, runtime_checkable

from nx_engine.contracts.pricing import GpuUsage, Money, TokenUsage
from nx_engine.core.errors import AppError

#: The GPU in this computer. Without a price it costs nothing, and its hours are still recorded.
THIS_COMPUTER = "own_gpu:local"

#: Topics on ``core.events``.
ENTRY_RECORDED = "cost.entry_recorded"  # data: entry_id
BUDGET_ALERT = "cost.budget_alert"
"""Data: ``budget_id`` and ``percent``. Also ``project_id`` and ``line_id``, but only where they are known:
an agent can work for more than one project."""


class CostError(AppError):
    """A refusal a person can act on: a stable code, a plain sentence and a next step."""

    title = "The ledger refused this"

    def __init__(self, code: str, detail: str, next_step: str, *, status: int = 422) -> None:
        super().__init__(detail, next_step=next_step, code=f"cost.{code}")
        self.status = status


# --------------------------------------------------------------------------- entries


class Activity(StrEnum):
    """What the money was spent on."""

    TRAINING = "training"
    GENERATION = "generation"  # training pairs, teacher answers, classification
    EVALUATION = "evaluation"  # tests, judges and the fit check
    SERVING = "serving"  # answers to agents, and the GPUs that wait for them

    @property
    def spending(self) -> Spending:
        return Spending.TRAINING if self is Activity.TRAINING else Spending.INFERENCE


class Spending(StrEnum):
    """The two kinds of spending that a budget can cover (FIN-2)."""

    TRAINING = "training"
    INFERENCE = "inference"


class Basis(StrEnum):
    """How sure the amount is."""

    MEASURED = "measured"  # the provider named the amount
    CALCULATED = "calculated"  # real use × a price from the price book
    ESTIMATED = "estimated"  # the use itself is an estimate


class SourceKind(StrEnum):
    JOB = "job"
    REQUEST = "request"


@dataclass(frozen=True, slots=True)
class CostSource:
    """The job or request that a click on the entry opens."""

    kind: SourceKind
    id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class CostScope:
    """Who a cost belongs to. Fill in all you know.

    Business unit and cost centre come from the project when you leave them out. What stays empty
    is shown as "not assigned", and never dropped.
    """

    activity: Activity
    project_id: str | None = None
    line_id: str | None = None
    job_id: str | None = None
    agent_id: str | None = None
    business_unit: str | None = None
    cost_centre: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class CostEntry:
    """What you send to the ledger."""

    key: str
    """Your own ID for this use, such as the request ID. The same key counts once."""

    occurred_at: datetime
    """The start of the request, or of this part of the run. It decides the price and the month."""

    scope: CostScope
    source: CostSource
    item: str | None = None
    """The model ID, or the GPU for ``GpuUsage``."""

    path: str | None = None
    """The way of buying, as in the price book. ``THIS_COMPUTER`` for a local model or GPU."""

    usage: TokenUsage | GpuUsage | None = None
    usage_estimated: bool = False
    measured_amount: Money | None = None
    """Only when the provider named the amount. Leave it out otherwise."""

    note: str = ""

    idle: bool | None = None
    """Only for the GPUs that answer requests: True while they waited for one, False while they
    worked, None when nobody measured it. ``record_gpu_time`` fills it in."""


@dataclass(frozen=True, slots=True)
class GpuLineUse:
    """One model line on a server."""

    line_id: str
    tokens: int
    """What the server read and wrote for this line in this time: input and output tokens."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GpuTime:
    """The GPUs that a model server held for a while, whether it worked or waited."""

    key: str
    """Your own ID for this piece of time, such as the ID of the server and its start. It counts
    once."""

    started_at: datetime
    seconds: int
    """How long the server held the GPUs. At most an hour, so that prices and months stay right."""

    busy_seconds: int | None
    """The part in which it worked on at least one request. None when nobody measured it."""

    gpu: str
    """As in the price book."""

    path: str
    """The way of buying. ``THIS_COMPUTER`` for the GPU in this computer."""

    gpu_count: int = 1
    lines: tuple[GpuLineUse, ...] = ()
    """Every model line that was loaded on this server, also one without a single request."""

    source: CostSource
    """The job or the model server."""


MAX_GPU_TIME = 3600
"""Seconds in one ``GpuTime``."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LedgerEntry:
    """An entry as it stands in the ledger. It never changes.

    ``amount`` is ``None`` while the price is unknown. Never show that as zero.
    """

    id: str
    sequence: int
    recorded_at: datetime
    entry: CostEntry
    basis: Basis
    amount: Money | None
    price_id: str | None = None
    notes: tuple[str, ...] = ()
    corrects: str | None = None
    """The entry that this one corrects. ``amount`` is then the difference."""

    @property
    def is_open(self) -> bool:
        return self.amount is None


@dataclass(frozen=True, slots=True)
class Receipt:
    entry: LedgerEntry
    already_recorded: bool  # the same entry came before, and counts once


# --------------------------------------------------------------------------- totals


class GroupBy(StrEnum):
    PROJECT = "project"
    LINE = "line"
    JOB = "job"
    AGENT = "agent"
    BUSINESS_UNIT = "business_unit"
    COST_CENTRE = "cost_centre"
    ACTIVITY = "activity"
    MODEL = "model"
    NOTHING = "nothing"  # one row


@dataclass(frozen=True, slots=True, kw_only=True)
class CostFilter:
    """Which entries count. ``start`` is included, ``end`` is not.

    An empty text asks for what is not assigned: ``business_unit=""`` gives the entries without one.
    """

    start: datetime | None = None
    end: datetime | None = None
    project_id: str | None = None
    line_id: str | None = None
    job_id: str | None = None
    agent_id: str | None = None
    business_unit: str | None = None
    cost_centre: str | None = None
    activity: Activity | None = None
    known_at: datetime | None = None
    """Leave out entries recorded later. Shows a total as it was before a correction."""

    open_only: bool = False
    """Only the entries whose price is still unknown."""

    idle: bool | None = None
    """True: only the GPU time in which a server waited for requests. False: in which it worked."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TotalRow:
    """The sum of some entries. Amounts in different currencies stay apart."""

    key: str | None  # None is "not assigned"
    amounts: tuple[Money, ...]  # one for each currency, by code. Empty when all of it was free
    entries: int
    open_entries: int  # entries whose price is unknown: say so beside every total
    estimated_entries: int
    input_tokens: int = 0
    output_tokens: int = 0
    gpu_seconds: int = 0

    def amount(self, currency: str) -> Money:
        return next((a for a in self.amounts if a.currency == currency), Money.zero(currency))


@dataclass(frozen=True, slots=True, kw_only=True)
class Totals:
    group_by: GroupBy
    rows: tuple[TotalRow, ...]
    total: TotalRow


@dataclass(frozen=True, slots=True)
class EntryPage:
    items: tuple[LedgerEntry, ...]
    next_cursor: str | None = None


# --------------------------------------------------------------------------- budgets


class BudgetScope(StrEnum):
    """What a budget belongs to."""

    PROJECT = "project"
    LINE = "line"
    JOB = "job"
    AGENT = "agent"


class BudgetPeriod(StrEnum):
    MONTH = "month"  # starts again on the first day of each month, 00:00 UTC
    TOTAL = "total"  # never starts again


class WhenReached(StrEnum):
    STOP = "stop"
    USE_CHEAPER_MODEL = "use_cheaper_model"


@dataclass(frozen=True, slots=True, kw_only=True)
class Budget:
    """A hard limit. One project, line, job or agent can have one for each spending and period."""

    name: str
    scope: BudgetScope
    scope_id: str
    limit: Money
    period: BudgetPeriod = BudgetPeriod.MONTH
    spending: Spending | None = None  # None covers training and inference together
    when_reached: WhenReached = WhenReached.STOP
    cheaper_model: str | None = None
    """Needed for ``use_cheaper_model``."""

    switch_at_percent: int = 80
    """From this share on, only the cheaper model is allowed. At 100% every paid call stops
    (80% is a proposed starting value)."""

    id: str | None = None  # filled in by the module


class BudgetAction(StrEnum):
    GO_ON = "go_on"
    STOP = "stop"
    USE_CHEAPER_MODEL = "use_cheaper_model"
    ASK = "ask"  # running work whose limit was lowered: pause it and ask the user


@dataclass(frozen=True, slots=True, kw_only=True)
class BudgetState:
    """Where a budget stands. ``held`` is money for calls that are under way."""

    id: str
    name: str
    limit: Money
    spent: Money
    held: Money
    open_entries: int = 0

    @property
    def left(self) -> Money:
        return self.limit - self.spent - self.held

    @property
    def percent_used(self) -> Decimal:
        """Spent and held, as a percentage of the limit, cut to one decimal place."""
        used = self.spent.total_picos + self.held.total_picos
        limit = self.limit.total_picos
        if limit == 0:
            return Decimal(100)
        return Decimal(used * 1000 // limit) / 10


@dataclass(frozen=True, slots=True, kw_only=True)
class BudgetDecision:
    """May this be spent? ``reason`` and ``next_step`` are written for the user."""

    action: BudgetAction
    code: str = "within_budget"
    reason: str = ""
    next_step: str = ""
    budget: BudgetState | None = None  # the budget that decided, if one did
    cheaper_model: str | None = None

    @property
    def allowed(self) -> bool:
        return self.action is BudgetAction.GO_ON

    def require(self) -> None:
        """Raise ``BudgetRefusedError`` unless the work may go on."""
        if not self.allowed:
            raise BudgetRefusedError(self)


class BudgetRefusedError(CostError):
    title = "The budget does not allow this"

    def __init__(self, decision: BudgetDecision) -> None:
        super().__init__(decision.code, decision.reason, decision.next_step, status=403)
        self.decision = decision


@dataclass(frozen=True, slots=True)
class Reservation:
    """Money held for work that is about to start. ``id`` is ``None`` when it was refused."""

    decision: BudgetDecision
    id: str | None = None
    amount: Money | None = None


# --------------------------------------------------------------------------- net savings


class SavingState(StrEnum):
    REPORTED = "reported"
    NO_BASELINE = "no_baseline"
    """Nobody has frozen what the work cost before, so there is nothing to compare with."""
    TRAFFIC_UNKNOWN = "traffic_unknown"
    """The router is off, so nobody knows which requests the tuned model answered."""


class DeductionKind(StrEnum):
    """What a gross saving leaves out (FIN-3)."""

    TRAINING = "training"
    EXAMPLES = "examples"  # making training examples
    EVALUATION = "evaluation"
    IDLE_GPUS = "idle_gpus"
    FAILED_ANSWERS = "failed_answers"  # and the answers that another model gave instead
    LOST_CACHE = "lost_cache"


@dataclass(frozen=True, slots=True, kw_only=True)
class Deduction:
    kind: DeductionKind
    amount: Money | None
    """None: it cannot be told apart. Show "not available", never zero."""
    detail: str


class RealSaving(StrEnum):
    """Where the real net saving is, seen from the number that is shown."""

    LOWER = "lower"
    HIGHER = "higher"
    THE_SAME = "the_same"


@dataclass(frozen=True, slots=True, kw_only=True)
class SavingCaveat:
    """Something that a reader has to know. Say "at most" when the real saving is lower."""

    text: str
    real_saving: RealSaving


@dataclass(frozen=True, slots=True, kw_only=True)
class NetSaving:
    """What a model line saved in one month. All amounts are rounded, and add up exactly::

    gross = old_cost - answers_cost
    net = gross - every deduction

    An amount that nobody knows is None. It is left out, and ``caveats`` says so.
    """

    line_id: str
    month: str
    """Such as ``2026-12``, in UTC."""
    state: SavingState
    reason: str
    """In one sentence, also why there is no number."""
    next_step: str = ""
    is_over: bool = True
    """False while the month still runs."""
    requests: int = 0
    old_cost: Money | None = None
    answers_cost: Money | None = None
    """None beside a net saving: nobody knows yet what the answers cost, so it is "at most"."""
    gross: Money | None = None
    deductions: tuple[Deduction, ...] = ()
    net: Money | None = None
    """Below zero when the tuned model cost more than the model before it."""
    caveats: tuple[SavingCaveat, ...] = ()

    @property
    def is_at_most(self) -> bool:
        """A cost is missing, so the real net saving is lower than ``net``."""
        return any(it.real_saving is RealSaving.LOWER for it in self.caveats)


# --------------------------------------------------------------------------- interface


@runtime_checkable
class Cost(Protocol):
    @property
    def is_sample_data(self) -> bool:
        """True for the stand-in."""
        ...

    def record(self, entry: CostEntry) -> Receipt:
        """Add an entry. The same entry twice counts once.

        A key that comes back with other content is refused with ``entry_key_reused``.
        """
        ...

    def record_gpu_time(self, time: GpuTime) -> tuple[Receipt, ...]:
        """Add the GPU time of a model server, as one entry or more for each model line on it.

        Time in which it worked is split by tokens. Time in which it waited is split into equal
        parts, because each line kept it running. Without lines it belongs to no line.
        """
        ...

    def savings(self, line_id: str, month: str) -> NetSaving:
        """What the tuned model of a line saved in a month such as ``2026-12``, after everything
        that it cost. Without a frozen baseline there is no number."""
        ...

    def correct(self, entry_id: str, amount: Money, reason: str) -> LedgerEntry:
        """Set the right amount for an entry. The ledger adds the difference as a new entry."""
        ...

    def get(self, entry_id: str) -> LedgerEntry | None: ...

    def entries(
        self, filter: CostFilter | None = None, *, cursor: str | None = None, limit: int = 50
    ) -> EntryPage:
        """The rows behind a total, in the order they were recorded. At most 200 at a time."""
        ...

    def totals(self, group_by: GroupBy, filter: CostFilter | None = None) -> Totals:
        """Sums over the entries. Every way of grouping gives the same ``total``."""
        ...

    def check_budget(
        self,
        scope: CostScope,
        amount: Money | None,
        *,
        model: str | None = None,
        running: bool = False,
    ) -> BudgetDecision:
        """May this amount be spent now? It holds nothing, so use ``reserve`` before paid work.

        ``None`` means that the price is unknown. A limit cannot be kept without a price, so this
        is refused wherever a budget applies. ``running`` marks work that has already started.
        """
        ...

    def reserve(
        self,
        scope: CostScope,
        amount: Money | None,
        *,
        key: str,
        model: str | None = None,
        running: bool = False,
    ) -> Reservation:
        """Check every budget that applies and hold the amount, in one step.

        Give an upper estimate. The same key returns the same reservation.
        """
        ...

    def settle(self, reservation_id: str, entry: CostEntry) -> Receipt:
        """Record the real cost and free what was held."""
        ...

    def release(self, reservation_id: str) -> None:
        """Free what was held, because nothing was used. Doing it twice is harmless."""
        ...

    def set_budget(self, budget: Budget, *, reason: str = "") -> Budget:
        """Create a budget, or change the one with the same scope, spending and period.

        Raising a limit needs a reason.
        """
        ...

    def budgets(self, scope: BudgetScope, scope_id: str) -> tuple[tuple[Budget, BudgetState], ...]:
        """The budgets of one project, line, job or agent, and where each stands now."""
        ...

    def budget(self, budget_id: str) -> tuple[Budget, BudgetState] | None:
        """One budget, and where it stands now. None when it was removed."""
        ...
