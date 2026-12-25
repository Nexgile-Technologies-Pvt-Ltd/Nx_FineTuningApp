"""The rules of the ledger and the budgets, without any storage.

The real module and the stand-in both use them, so that both decide in the same way.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from fractions import Fraction

from nx_engine.contracts.cost import (
    THIS_COMPUTER,
    Basis,
    Budget,
    BudgetAction,
    BudgetDecision,
    BudgetPeriod,
    BudgetScope,
    BudgetState,
    CostEntry,
    CostError,
    CostFilter,
    CostScope,
    GroupBy,
    LedgerEntry,
    TotalRow,
    Totals,
    WhenReached,
)
from nx_engine.contracts.pricing import (
    GpuUsage,
    Money,
    PathKind,
    PriceStatus,
    Pricing,
    PurchasePath,
    TokenUsage,
    gpu_cost,
    token_cost,
)

#: A budget sends one alert at each of these shares (proposed).
ALERT_PERCENTS = (50, 80, 100)

MAX_PAGE = 200

# --------------------------------------------------------------------------- the ledger


@dataclass(frozen=True, slots=True)
class PricedUse:
    """What the ledger makes of an entry."""

    amount: Money | None
    basis: Basis
    price_id: str | None = None
    notes: tuple[str, ...] = ()


def work_out_amount(entry: CostEntry, pricing: Pricing) -> PricedUse:
    """The one place that turns a use into an amount."""
    if entry.measured_amount is not None:
        return PricedUse(entry.measured_amount, Basis.MEASURED)
    basis = Basis.ESTIMATED if entry.usage_estimated else Basis.CALCULATED
    if entry.usage is None or entry.item is None or entry.path is None:
        return PricedUse(None, basis, None, ("The entry does not say what was used.",))
    path = PurchasePath.parse(entry.path)
    if isinstance(entry.usage, TokenUsage):
        if path.kind is PathKind.OWN_GPU:
            note = "Tokens on own GPUs have no price. The GPU hours are entries of their own."
            return PricedUse(Money.zero("USD"), basis, None, (note,))
        answer = pricing.price(entry.item, path, entry.occurred_at)
        if answer.price is not None:
            result = token_cost(answer.price, entry.usage)
            return PricedUse(result.amount, basis, result.price_id, result.used)
        return PricedUse(None, basis, None, (answer.reason,))
    gpu = pricing.gpu_price(entry.item, path, entry.occurred_at)
    if gpu.price is not None:
        result = gpu_cost(gpu.price, entry.usage)
        return PricedUse(result.amount, basis, result.price_id, result.used)
    if str(path) == THIS_COMPUTER and gpu.status is PriceStatus.UNKNOWN:
        note = "This GPU has no price, so its hours count and the amount is zero."
        return PricedUse(Money.zero("USD"), basis, None, (note,))
    return PricedUse(None, basis, None, (gpu.reason,))


def group_key(entry: LedgerEntry, group_by: GroupBy) -> str | None:
    scope = entry.entry.scope
    match group_by:
        case GroupBy.PROJECT:
            return scope.project_id
        case GroupBy.LINE:
            return scope.line_id
        case GroupBy.JOB:
            return scope.job_id
        case GroupBy.AGENT:
            return scope.agent_id
        case GroupBy.BUSINESS_UNIT:
            return scope.business_unit
        case GroupBy.COST_CENTRE:
            return scope.cost_centre
        case GroupBy.ACTIVITY:
            return scope.activity.value
        case GroupBy.MODEL:
            return entry.entry.item
        case GroupBy.NOTHING:
            return None


def add_up(key: str | None, entries: Sequence[LedgerEntry]) -> TotalRow:
    """One total row. A correction adds money, but no second use and no second entry."""
    sums: dict[str, int] = {}
    corrected = {entry.corrects for entry in entries if entry.corrects}
    originals = [entry for entry in entries if entry.corrects is None]
    for entry in entries:
        # a free entry has no real currency, so it does not open a column of its own
        if entry.amount is not None and entry.amount.total_picos != 0:
            currency = entry.amount.currency
            sums[currency] = sums.get(currency, 0) + entry.amount.total_picos
    uses = [entry.entry.usage for entry in originals]
    return TotalRow(
        key=key,
        amounts=tuple(Money.from_picos(sums[code], code) for code in sorted(sums)),
        entries=len(originals),
        open_entries=len(still_open(entries)),
        estimated_entries=sum(
            1 for e in originals if e.basis is Basis.ESTIMATED and e.id not in corrected
        ),
        input_tokens=sum(use.input_tokens for use in uses if isinstance(use, TokenUsage)),
        output_tokens=sum(use.output_tokens for use in uses if isinstance(use, TokenUsage)),
        gpu_seconds=sum(use.gpu_seconds for use in uses if isinstance(use, GpuUsage)),
    )


def group(group_by: GroupBy, entries: Sequence[LedgerEntry]) -> Totals:
    """Rows by one field. "Not assigned" comes last, and the total never depends on the field."""
    groups: dict[str | None, list[LedgerEntry]] = {}
    for entry in entries:
        groups.setdefault(group_key(entry, group_by), []).append(entry)
    keys = sorted(groups, key=lambda key: (key is None, key or ""))
    return Totals(
        group_by=group_by,
        rows=tuple(add_up(key, groups[key]) for key in keys),
        total=add_up(None, entries),
    )


def matches(entry: LedgerEntry, chosen: CostFilter) -> bool:
    at, scope = entry.entry.occurred_at, entry.entry.scope
    if chosen.start is not None and at < chosen.start:
        return False
    if chosen.end is not None and at >= chosen.end:
        return False
    if chosen.known_at is not None and entry.recorded_at > chosen.known_at:
        return False
    if chosen.idle is not None and entry.entry.idle is not chosen.idle:
        return False
    return all(
        wanted is None or wanted == (value or "")
        for wanted, value in (
            (chosen.project_id, scope.project_id),
            (chosen.line_id, scope.line_id),
            (chosen.job_id, scope.job_id),
            (chosen.agent_id, scope.agent_id),
            (chosen.business_unit, scope.business_unit),
            (chosen.cost_centre, scope.cost_centre),
            (chosen.activity, scope.activity),
        )
    )


def amount_now(entry: LedgerEntry, corrections: Sequence[LedgerEntry]) -> Money | None:
    """What this cost comes to with its corrections. ``None`` while the price is unknown."""
    amounts = [e.amount for e in (entry, *corrections) if e.amount is not None]
    # the first amount can be a free one without a real currency
    amounts = [amount for amount in amounts if amount.total_picos] or amounts[:1]
    return sum(amounts[1:], amounts[0]) if amounts else None


def still_open(entries: Sequence[LedgerEntry]) -> list[LedgerEntry]:
    """The entries whose price is still unknown."""
    corrected = {entry.corrects for entry in entries if entry.corrects}
    return [e for e in entries if e.corrects is None and e.is_open and e.id not in corrected]


def check_entry(entry: CostEntry) -> None:
    """Refuse an entry that could never be explained later."""
    if not entry.key.strip():
        raise CostError(
            "entry_key_missing",
            "This cost has no key, so the ledger could count it twice.",
            "Send the ID of the request or of this part of the job as the key.",
        )
    if entry.occurred_at.tzinfo is None:
        raise CostError(
            "time_without_zone",
            "This cost has a time without a time zone, so its month is not clear.",
            "Send the time in UTC, for example 2026-12-25T09:00:00Z.",
        )
    if entry.usage is None and entry.measured_amount is None:
        raise CostError(
            "entry_without_use",
            "This cost names neither an amount nor what was used.",
            "Send the tokens or the GPU time, or the amount on the bill.",
        )
    if entry.idle is not None and not isinstance(entry.usage, GpuUsage):
        raise CostError(
            "idle_without_gpu",
            "Only GPU time can be time in which a server waited.",
            "Send the time with `record_gpu_time`.",
        )


def difference(
    original: LedgerEntry, earlier: Iterable[Money | None], amount: Money, reason: str
) -> Money:
    """What a correction has to add, so that the entry comes to ``amount``."""
    if not reason.strip():
        raise CostError(
            "correction_needs_reason",
            "A correction needs a reason.",
            "Write down why the amount changes. The old entry stays as it is.",
        )
    result = amount
    for before in (original.amount, *earlier):
        # a free entry can be corrected into any currency
        if before is not None and before.total_picos != 0:
            result = result - before
    return result


def key_reused(key: str) -> CostError:
    return CostError(
        "entry_key_reused",
        f"The key “{key}” already belongs to another cost, so this one was not added.",
        "Use a new key for each request or part of a job, or correct the first entry.",
        status=409,
    )


def entry_not_found(entry_id: str) -> CostError:
    return CostError(
        "entry_not_found",
        f"There is no cost entry “{entry_id}” that can be corrected.",
        "Open the ledger and choose the first entry of this cost.",
        status=404,
    )


def reservation_not_found(reservation_id: str) -> CostError:
    return CostError(
        "reservation_not_found",
        f"No money is held under “{reservation_id}”.",
        "Reserve the amount first, then settle or release it.",
        status=404,
    )


def removal_needs_reason() -> CostError:
    return CostError(
        "budget_raise_needs_reason",
        "Without this budget there is no limit any more, and no reason was given.",
        "Write down why the limit goes away. The reason is kept in the activity log.",
    )


def budget_not_found(budget_id: str) -> CostError:
    return CostError(
        "budget_not_found",
        f"There is no budget “{budget_id}”.",
        "Reload the list of budgets.",
        status=404,
    )


def read_cursor(cursor: str | None, limit: int) -> int:
    if not 1 <= limit <= MAX_PAGE:
        raise CostError(
            "limit_invalid",
            f"A page can hold 1 to {MAX_PAGE} entries, not {limit}.",
            f"Ask for {MAX_PAGE} at most, and use the cursor for the rest.",
        )
    if cursor is None:
        return 0
    if not cursor.isascii() or not cursor.isdigit():
        raise CostError(
            "cursor_invalid", "This is not a cursor from an earlier page.", "Start at page one."
        )
    return int(cursor)


# --------------------------------------------------------------------------- the budgets


@dataclass(frozen=True, slots=True)
class Standing:
    """One budget, where it stands, and whether its limit was set below what was already spent."""

    budget: Budget
    state: BudgetState
    lowered_below_spent: bool = False


def check_new_budget(budget: Budget, old: Budget | None, reason: str) -> None:
    """Refuse a budget that cannot work, and a higher limit without a reason."""
    if budget.limit < Money.zero(budget.limit.currency):
        raise CostError("budget_negative", "A limit cannot be below zero.", "Enter zero or more.")
    if budget.limit.picos:
        raise CostError(
            "budget_too_fine",
            "A limit has at most six decimal places.",
            "Round the limit.",
        )
    if budget.when_reached is WhenReached.USE_CHEAPER_MODEL and not budget.cheaper_model:
        raise CostError(
            "budget_needs_model",
            "This budget switches to a cheaper model, but no model is named.",
            "Choose the cheaper model, or let the budget stop the work.",
        )
    if not 1 <= budget.switch_at_percent <= 100:
        raise CostError(
            "budget_switch_invalid",
            "The share at which the budget switches must be from 1% to 100%.",
            "Enter a number from 1 to 100.",
        )
    if old is None or reason.strip():
        return
    if old.limit.currency != budget.limit.currency or old.limit < budget.limit:
        raise CostError(
            "budget_raise_needs_reason",
            f"The limit of “{old.name}” would change from {old.limit.show()} to "
            f"{budget.limit.show()}, and no reason was given.",
            "Write down why the limit goes up. The reason is kept in the activity log.",
        )


def budget_identity(budget: Budget) -> tuple[str, str, str | None, str]:
    """Two budgets with the same identity are the same budget."""
    return (budget.scope, budget.scope_id, budget.spending, budget.period)


def period_start(period: BudgetPeriod, now: datetime) -> datetime | None:
    """The start of the running month in UTC. ``None`` means that everything counts."""
    if period is BudgetPeriod.TOTAL:
        return None
    return now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def state_of(budget: Budget, spent: Sequence[LedgerEntry], held: Iterable[Money]) -> BudgetState:
    """Where a budget stands. Only amounts in its own currency can count towards it."""
    assert budget.id is not None
    currency = budget.limit.currency
    total = add_up(None, spent)
    on_hold = Money.zero(currency)
    for amount in held:
        if amount.currency == currency:
            on_hold += amount
    return BudgetState(
        id=budget.id,
        name=budget.name,
        limit=budget.limit,
        spent=total.amount(currency),
        held=on_hold,
        open_entries=total.open_entries,
    )


def is_below_spent(state: BudgetState) -> bool:
    return state.limit < state.spent


def applies(budget: Budget, scope: CostScope) -> bool:
    """Does this budget cover this spending?"""
    if budget.spending is not None and budget.spending is not scope.activity.spending:
        return False
    owner = {
        BudgetScope.PROJECT: scope.project_id,
        BudgetScope.LINE: scope.line_id,
        BudgetScope.JOB: scope.job_id,
        BudgetScope.AGENT: scope.agent_id,
    }[budget.scope]
    return owner == budget.scope_id


_STRICTEST_FIRST = (BudgetAction.STOP, BudgetAction.ASK, BudgetAction.USE_CHEAPER_MODEL)


def decide(
    standings: Iterable[Standing], amount: Money | None, model: str | None, running: bool
) -> BudgetDecision:
    """Ask every budget that applies. The strictest answer wins, and free work always goes on."""
    if amount is not None and amount.total_picos == 0:
        return BudgetDecision(action=BudgetAction.GO_ON, code="free")
    answers = [_ask_one(standing, amount, model, running) for standing in standings]
    for action in _STRICTEST_FIRST:
        for answer in answers:
            if answer.action is action:
                return answer
    tightest = min(
        (answer.budget for answer in answers if answer.budget is not None),
        key=lambda state: state.left.total_picos,
        default=None,
    )
    return BudgetDecision(action=BudgetAction.GO_ON, budget=tightest)


def _ask_one(
    standing: Standing, amount: Money | None, model: str | None, running: bool
) -> BudgetDecision:
    budget, state = standing.budget, standing.state
    period = " a month" if budget.period is BudgetPeriod.MONTH else ""
    limit = f"The budget “{budget.name}” has a limit of {state.limit.show()}{period}."
    if amount is None:
        return BudgetDecision(
            action=BudgetAction.STOP,
            code="price_unknown",
            reason=f"{limit} The price of this work is unknown, so the limit cannot be kept.",
            next_step="Add the price in the price book, then try again.",
            budget=state,
        )
    if amount.currency != state.limit.currency:
        return BudgetDecision(
            action=BudgetAction.STOP,
            code="budget_other_currency",
            reason=f"{limit} This work is priced in {amount.currency}, and the app never converts "
            "a currency by itself.",
            next_step=f"Set a budget in {amount.currency}, or add the price in "
            f"{state.limit.currency}.",
            budget=state,
        )
    used = f"{state.spent.show()} is spent"
    if state.held.total_picos:
        used += f" and {state.held.show()} is held for work under way"
    if running and standing.lowered_below_spent:
        return BudgetDecision(
            action=BudgetAction.ASK,
            code="budget_lowered",
            reason=f"{limit} It was lowered while this work was running, and {used}.",
            next_step="Decide whether this work may finish: raise the limit, or stop the work.",
            budget=state,
        )
    after = state.spent + state.held + amount
    cheaper = budget.cheaper_model
    switches = budget.when_reached is WhenReached.USE_CHEAPER_MODEL and model != cheaper
    share = Fraction(budget.switch_at_percent, 100)
    if switches and after.total_picos > share * state.limit.total_picos:
        return BudgetDecision(
            action=BudgetAction.USE_CHEAPER_MODEL,
            code="budget_switch",
            reason=f"{limit} {used}. From {budget.switch_at_percent}% on, only the cheaper model "
            f"{cheaper} is used.",
            next_step=f"Use {cheaper}, or raise the limit with a reason.",
            budget=state,
            cheaper_model=cheaper,
        )
    if after > state.limit:
        return BudgetDecision(
            action=BudgetAction.STOP,
            code="budget_reached",
            reason=f"{limit} {used}, and this work needs up to {amount.show()}.",
            next_step=_after_the_limit(budget),
            budget=state,
        )
    return BudgetDecision(action=BudgetAction.GO_ON, budget=state)


def _after_the_limit(budget: Budget) -> str:
    if budget.period is BudgetPeriod.MONTH:
        return "Raise the limit with a reason, or wait for the next month."
    return "Raise the limit with a reason."


LEDGER_UNREADABLE = BudgetDecision(
    action=BudgetAction.STOP,
    code="ledger_unreadable",
    reason="The cost ledger cannot be read, so nobody can say what is left of the budget.",
    next_step="Restart the app. If this stays, restore the latest backup of the workspace.",
)


def percents_reached(spent: Money, limit: Money) -> tuple[int, ...]:
    """The alert shares that spending has reached. Money that is only held does not count."""
    return tuple(p for p in ALERT_PERCENTS if spent.total_picos * 100 >= limit.total_picos * p)
