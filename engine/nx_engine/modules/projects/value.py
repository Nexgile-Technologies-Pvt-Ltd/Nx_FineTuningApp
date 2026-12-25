"""What the traffic of a period cost, and what the same traffic would have cost with a baseline (WS-3).

Three rules hold everywhere here:

* Nothing is estimated and nothing is guessed. What cannot be compared is counted and named.
* A total is the sum of its rows, and never a number of its own. Amounts stay exact until they are shown.
* Each request is compared at the price of the baseline that counted when it arrived.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from itertools import pairwise
from typing import Protocol

from nx_engine.contracts.cost import Activity, Cost, CostFilter, GroupBy, TotalRow
from nx_engine.contracts.pricing import (
    Money,
    Pricing,
    TokenPrice,
    TokenUsage,
    round_half_even,
    token_cost,
)
from nx_engine.contracts.router import DecisionFilter, ModelKind, UsageGroup, UsageRow

from .periods import Days, Period

_BY = (UsageGroup.PROJECT, UsageGroup.LINE, UsageGroup.TARGET, UsageGroup.KIND)


@dataclass(frozen=True, slots=True, kw_only=True)
class Baseline:
    """What the savings are measured against: a model and the way of buying it."""

    model: str
    path: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Rate:
    """What one unit of a currency is worth in the currency of the report, as a person read it."""

    rate: Decimal
    read_on: date


@dataclass(frozen=True, slots=True, kw_only=True)
class ValueSettings:
    baseline: Baseline | None = None
    currency: str | None = None
    """Amounts in other currencies are shown in this one, if they have a rate."""
    rates: Mapping[str, Rate] = field(default_factory=dict)

    def convert(self, picos: int, currency: str, target: str) -> int | None:
        """None without a rate. Nothing is ever turned into another currency by itself."""
        if picos == 0 or currency == target:
            return picos
        rate = self.rates.get(currency)
        if rate is None or target != self.currency:
            return None
        return round_half_even(picos * Fraction(rate.rate))


class Traffic(Protocol):
    """The one call of `Router` that is needed here."""

    def usage(
        self, where: DecisionFilter | None = None, *, by: Sequence[UsageGroup] = ()
    ) -> Sequence[UsageRow]: ...


class LeftOut(StrEnum):
    """Why a request is not in the saving."""

    NO_TOKENS = "no_tokens"
    NO_PRICE = "no_price"
    OTHER_CURRENCY = "other_currency"
    NO_BASELINE_PRICE = "no_baseline_price"


@dataclass(frozen=True, slots=True)
class RowKey:
    project_id: str | None
    line_id: str | None
    target_id: str | None
    """The model that answered, or the GPU when `kind` is None and there are GPU hours."""
    kind: ModelKind | None
    is_gpu: bool = False


@dataclass(slots=True)
class Sums:
    """Exact sums over requests and GPU hours. Amounts are in millionths of a micro-unit."""

    requests: int = 0
    failed: int = 0
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    gpu_seconds: int = 0
    paid: Counter[str] = field(default_factory=Counter)
    """By currency. What had no price is not in it."""
    requests_without_price: int = 0
    gpu_entries_without_price: int = 0
    compared: int = 0
    """The requests in the saving."""
    would_cost: int = 0
    """What the compared requests would have cost with the baseline."""
    did_cost: int = 0
    """What the compared requests and the GPU hours really cost."""
    left_out: Counter[LeftOut] = field(default_factory=Counter)
    gpu_left_out: Counter[str] = field(default_factory=Counter)
    """GPU costs that are not in the saving, by currency."""

    def add(self, other: Sums) -> None:
        for name in (
            "requests",
            "failed",
            "input_tokens",
            "cached_input_tokens",
            "output_tokens",
            "gpu_seconds",
            "requests_without_price",
            "gpu_entries_without_price",
            "compared",
            "would_cost",
            "did_cost",
        ):
            setattr(self, name, getattr(self, name) + getattr(other, name))
        # `Counter + Counter` would drop a sum below zero, and a correction can be one.
        self.paid.update(other.paid)
        self.left_out.update(other.left_out)
        self.gpu_left_out.update(other.gpu_left_out)

    @property
    def saving(self) -> int:
        """Below zero when the baseline would have been cheaper."""
        return self.would_cost - self.did_cost

    @property
    def is_compared(self) -> bool:
        """GPUs without a single request cost money too, and that is a loss."""
        return self.compared > 0 or self.did_cost != 0

    def amounts(self) -> list[Money]:
        """What was paid, one amount for each currency. Empty when all of it was free."""
        return [Money.from_picos(sum_, code) for code, sum_ in sorted(self.paid.items()) if sum_]


@dataclass(frozen=True, slots=True)
class PriceSpan:
    """The price of the baseline from one moment to another."""

    start: datetime
    end: datetime
    price: TokenPrice | None
    reason: str = ""
    next_step: str = ""
    needs_check: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class Value:
    period: Period
    settings: ValueSettings
    currency: str | None
    """The currency of the savings. None without a price of the baseline."""
    prices: Sequence[PriceSpan]
    rows: Mapping[RowKey, Sums]
    steps: Sequence[tuple[Days, Sums]]
    total: Sums
    is_running: bool
    """The period is not over yet."""

    @property
    def tuned_requests(self) -> int:
        return self._requests(ModelKind.TUNED)

    @property
    def routed_requests(self) -> int:
        """The requests that a model got. A refused one had none."""
        return sum(self._requests(kind) for kind in ModelKind)

    def _requests(self, kind: ModelKind) -> int:
        return sum(sums.requests for key, sums in self.rows.items() if key.kind is kind)

    def paid_in_one(self) -> Money | None:
        """All costs in the currency that the user chose. None if a rate is missing."""
        target = self.settings.currency
        if target is None:
            return None
        parts = [
            self.settings.convert(picos, code, target) for code, picos in self.total.paid.items()
        ]
        known = [part for part in parts if part is not None]
        return Money.from_picos(sum(known), target) if len(known) == len(parts) else None


@dataclass(frozen=True, slots=True, kw_only=True)
class Wanted:
    period: Period
    settings: ValueSettings
    project_id: str | None = None
    line_id: str | None = None
    include_tests: bool = False
    step: date | None = None
    """Only the step with this day, for the rows behind one mark of the chart."""
    without_projects: frozenset[str] = frozenset()
    """What is only practice. It never counts in a sum over all projects."""
    without_lines: frozenset[str] = frozenset()
    """The model lines of those projects. The ledger knows the hours of a GPU by the line."""


def work_out(wanted: Wanted, router: Traffic, cost: Cost, pricing: Pricing, now: datetime) -> Value:
    settings = wanted.settings
    steps = wanted.period.steps()
    if wanted.step is not None:
        steps = tuple(days for days in steps if days.first <= wanted.step < days.after)
    spans = list(_prices(steps, settings.baseline, pricing)) if steps else []
    currency = _currency(settings, spans)
    rows: dict[RowKey, Sums] = {}
    by_step: list[tuple[Days, Sums]] = []
    for days in steps:
        here = Sums()
        if days.start < now:
            for span in _cut(spans, days.start, days.end):
                for use in router.usage(_where(wanted, span.start, span.end), by=_BY):
                    if use.keys[UsageGroup.PROJECT] in wanted.without_projects:
                        continue
                    sums = _of_requests(use, span.price, settings, currency)
                    here.add(sums)
                    rows.setdefault(_key(use), Sums()).add(sums)
            for key, row in _gpus(wanted, cost, days):
                sums = _of_gpu(row, settings, currency)
                here.add(sums)
                rows.setdefault(key, Sums()).add(sums)
        by_step.append((days, here))
    total = Sums()
    for sums in rows.values():
        total.add(sums)
    return Value(
        period=wanted.period,
        settings=settings,
        currency=currency,
        prices=[it for it in spans if settings.baseline is not None and it.start < now],
        rows=rows,
        steps=by_step,
        total=total,
        is_running=now < wanted.period.days.end,
    )


# --- The baseline ----------------------------------------------------------------------------------


def _prices(
    steps: Sequence[Days], baseline: Baseline | None, pricing: Pricing
) -> Iterator[PriceSpan]:
    """The price book changes at 00:00 UTC, and the period begins at midnight somewhere else."""
    start, end = steps[0].start, steps[-1].end
    if baseline is None:
        yield PriceSpan(start, end, None)
        return
    borders = [start]
    day = start.date() + timedelta(days=1)
    while (midnight := datetime.combine(day, time.min, tzinfo=UTC)) < end:
        borders.append(midnight)
        day += timedelta(days=1)
    open_span: PriceSpan | None = None
    for since, until in pairwise([*borders, end]):
        answer = pricing.price(baseline.model, baseline.path, since)
        same = open_span is not None and (
            (open_span.price and open_span.price.id) == (answer.price and answer.price.id)
        )
        if open_span is not None and not same:
            yield open_span
        open_span = PriceSpan(
            open_span.start if open_span is not None and same else since,
            until,
            answer.price,
            answer.reason,
            answer.next_step,
            answer.needs_check,
        )
    if open_span is not None:
        yield open_span


def _currency(settings: ValueSettings, spans: Sequence[PriceSpan]) -> str | None:
    """The currency of the baseline, or the one that the user chose when there is a rate for it."""
    prices = [span.price.currency for span in spans if span.price is not None]
    if not prices:
        return None
    chosen = settings.currency
    if chosen is not None and all(code == chosen or code in settings.rates for code in prices):
        return chosen
    return prices[-1]


def _cut(spans: Sequence[PriceSpan], start: datetime, end: datetime) -> Iterator[PriceSpan]:
    for span in spans:
        since, until = max(span.start, start), min(span.end, end)
        if since < until:
            yield PriceSpan(since, until, span.price)


# --- The traffic -----------------------------------------------------------------------------------


def _where(wanted: Wanted, start: datetime, end: datetime) -> DecisionFilter:
    return DecisionFilter(
        since=start,
        until=end,
        project_id=wanted.project_id,
        line_id=wanted.line_id,
        include_tests=wanted.include_tests,
    )


def _key(use: UsageRow) -> RowKey:
    kind = use.keys[UsageGroup.KIND]
    return RowKey(
        project_id=use.keys[UsageGroup.PROJECT],
        line_id=use.keys[UsageGroup.LINE],
        target_id=use.keys[UsageGroup.TARGET],
        kind=ModelKind(kind) if kind is not None else None,
    )


def _of_requests(
    use: UsageRow, price: TokenPrice | None, settings: ValueSettings, currency: str | None
) -> Sums:
    counted = use.requests - use.requests_without_tokens
    sums = Sums(
        requests=use.requests,
        failed=use.failed,
        input_tokens=use.input_tokens,
        cached_input_tokens=use.cached_input_tokens,
        output_tokens=use.output_tokens,
    )
    if use.requests_without_tokens:
        sums.left_out[LeftOut.NO_TOKENS] = use.requests_without_tokens
    if counted == 0:
        return sums
    if use.cost is None:
        sums.requests_without_price = counted
        sums.left_out[LeftOut.NO_PRICE] = counted
        return sums
    sums.paid[use.cost.currency] = use.cost.total_picos
    if price is None or currency is None:
        sums.left_out[LeftOut.NO_BASELINE_PRICE] = counted
        return sums
    usage = TokenUsage(
        use.input_tokens, use.output_tokens, use.cached_input_tokens, requests=counted
    )
    would = token_cost(price, usage).amount
    would_cost = settings.convert(would.total_picos, would.currency, currency)
    did_cost = settings.convert(use.cost.total_picos, use.cost.currency, currency)
    if would_cost is None or did_cost is None:
        sums.left_out[LeftOut.OTHER_CURRENCY] = counted
        return sums
    sums.compared, sums.would_cost, sums.did_cost = counted, would_cost, did_cost
    return sums


# --- The GPUs that answer --------------------------------------------------------------------------


def _gpus(wanted: Wanted, cost: Cost, days: Days) -> Iterator[tuple[RowKey, TotalRow]]:
    """The hours of the GPUs that wait for requests. The ledger counts them for a model line."""
    base = CostFilter(
        start=days.start,
        end=days.end,
        project_id=wanted.project_id,
        line_id=wanted.line_id,
        activity=Activity.SERVING,
    )
    if cost.totals(GroupBy.NOTHING, base).total.gpu_seconds == 0:
        return
    for line in cost.totals(GroupBy.LINE, base).rows:
        if line.gpu_seconds == 0 or line.key in wanted.without_lines:
            continue
        # An empty text asks the ledger for what belongs to no line.
        of_line = CostFilter(
            start=days.start,
            end=days.end,
            project_id=wanted.project_id,
            line_id=line.key or "",
            activity=Activity.SERVING,
        )
        for row in cost.totals(GroupBy.MODEL, of_line).rows:
            if row.gpu_seconds:
                yield RowKey(wanted.project_id, line.key, row.key, None, is_gpu=True), row


def _of_gpu(row: TotalRow, settings: ValueSettings, currency: str | None) -> Sums:
    sums = Sums(gpu_seconds=row.gpu_seconds, gpu_entries_without_price=row.open_entries)
    for amount in row.amounts:
        sums.paid[amount.currency] += amount.total_picos
        if currency is None:
            continue
        did_cost = settings.convert(amount.total_picos, amount.currency, currency)
        if did_cost is None:
            sums.gpu_left_out[amount.currency] += amount.total_picos
        else:
            sums.did_cost += did_cost
    return sums
