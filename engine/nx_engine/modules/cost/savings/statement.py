"""The calculation behind a net saving. No storage, no clock, and whole numbers only.

For each day::

    old cost      what the model before it would have cost for the same answers, at the prices of
                  the baseline, with as much from its cache as the tuned model has now
  - answers       what the ledger has for this line: requests, and GPU time in which it worked
  = gross saving
  - training, examples, evaluation    the part of this month
  - idle GPUs                         GPU time in which the server waited
  - failed answers                    their share of the GPU time, and what another model cost more
  - lost cache                        what the old model read from its cache, and the tuned one not
  = net saving

The net saving does not depend on how costs are told apart. When nobody measured how long the GPUs
waited, that cost stays in the answers. When nobody counted cached tokens, the old cost is already
the lower one.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date
from fractions import Fraction

from nx_engine.contracts.cost import (
    Activity,
    Deduction,
    DeductionKind,
    NetSaving,
    RealSaving,
    SavingCaveat,
    SavingState,
)
from nx_engine.contracts.fit import CostBaseline
from nx_engine.contracts.pricing import MICROS_PER_UNIT, PICOS_PER_MICRO, Money, round_half_even

from ..finance.month import Month, day_in_words
from .facts import DayFacts, LineFacts

UNIT = MICROS_PER_UNIT * PICOS_PER_MICRO
CENT = UNIT // 100

MADE = {
    Activity.TRAINING: DeductionKind.TRAINING,
    Activity.GENERATION: DeductionKind.EXAMPLES,
    Activity.EVALUATION: DeductionKind.EVALUATION,
}


@dataclass(frozen=True, slots=True, kw_only=True)
class DayResult:
    """One day, exact."""

    day: date
    requests: int
    input_tokens: int
    output_tokens: int
    cached_tokens: int | None
    """Read from the cache now. None: the model server does not say."""
    cached_before: int
    """What the old model would have read from its cache."""
    old_cost: int
    answers: int | None
    """None, here and in the next two: no cost of it has a price yet."""
    idle: int | None
    failed: int | None
    lost_cache: int | None

    @property
    def net(self) -> int:
        """Before the cost of making the model."""
        costs = (self.answers, self.idle, self.failed, self.lost_cache)
        return self.old_cost - sum(it or 0 for it in costs)


@dataclass(frozen=True, slots=True, kw_only=True)
class MadePart:
    """The part of one month's cost that this month carries."""

    kind: DeductionKind
    paid_in: Month
    total: int
    part: int
    number: int
    """1 in the month in which it was paid."""
    later: int
    """What later months still carry."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LineMonth:
    saving: NetSaving
    currency: str | None = None
    counted_from: date | None = None
    baseline: CostBaseline | None = None
    """The newest one that counted."""
    days: tuple[DayResult, ...] = ()
    made: tuple[MadePart, ...] = ()


def work_out(facts: LineFacts) -> LineMonth:
    is_over = facts.now >= facts.month.end
    refused = _why_no_number(facts)
    if refused is not None:
        state, reason, next_step = refused
        return LineMonth(
            saving=NetSaving(
                line_id=facts.line_id,
                month=str(facts.month),
                state=state,
                reason=reason,
                next_step=next_step,
                is_over=is_over,
            )
        )
    counted = _counted(facts)
    newest, first_day = counted[-1][1], counted[0][0]
    currency = newest.currency
    days = tuple(
        _day(facts.days[day], baseline, currency, _gpus_are_missing(facts))
        for day, baseline in counted
        if day in facts.days
    )
    made = tuple(_made(facts, currency))
    used = [facts.days[it.day] for it in days]
    saving = _statement(facts, currency, days, made, used, first_day, newest, is_over)
    return LineMonth(
        saving=saving,
        currency=currency,
        counted_from=first_day,
        baseline=newest,
        days=days,
        made=made,
    )


# --- Which baseline counts --------------------------------------------------------------------------


def baseline_on(baselines: Sequence[CostBaseline], day: date) -> CostBaseline | None:
    """The newest one that was frozen by then. It counts for the whole day on which it was frozen."""
    return next((it for it in baselines if it.frozen_at.astimezone(UTC).date() <= day), None)


def _why_no_number(facts: LineFacts) -> tuple[SavingState, str, str] | None:
    if not facts.baselines:
        return (
            SavingState.NO_BASELINE,
            "No saving is reported, because nobody has frozen what this work cost before.",
            "Freeze a baseline in the fit check of this model line.",
        )
    if baseline_on(facts.baselines, facts.month.last_day) is None:
        first = facts.baselines[-1].frozen_at.astimezone(UTC).date()
        return (
            SavingState.NO_BASELINE,
            f"No saving is reported, because the first baseline is of {day_in_words(first)}. There "
            "was nothing to compare with before.",
            "Look at a later month.",
        )
    if not facts.traffic_known:
        return (
            SavingState.TRAFFIC_UNKNOWN,
            "No saving is reported, because the router is switched off. So nobody knows which "
            "requests the tuned model answered.",
            "Turn the router on, and let the agents use its address.",
        )
    return None


def _counted(facts: LineFacts) -> list[tuple[date, CostBaseline]]:
    """The days of the month with a baseline, up to today, and never none. A baseline in another
    currency than the newest one ends the comparison: two currencies are never added up."""
    last = min(facts.month.last_day, facts.now.astimezone(UTC).date())
    found: list[tuple[date, CostBaseline]] = []
    for number in range(last.day, 0, -1):
        day = last.replace(day=number)
        baseline = baseline_on(facts.baselines, day)
        if baseline is None or (found and baseline.currency != found[0][1].currency):
            break
        found.insert(0, (day, baseline))
    return found


# --- One day ----------------------------------------------------------------------------------------


def _gpus_are_missing(facts: LineFacts) -> bool:
    """The line ran on own GPUs, and the ledger has not a second of them."""
    used = (
        gpus for day in facts.days.values() for gpus in (day.worked, day.waited, day.unmeasured)
    )
    return facts.own_gpus and not any(gpus.seconds for gpus in used)


def _day(facts: DayFacts, baseline: CostBaseline, currency: str, no_gpus: bool) -> DayResult:
    use = facts.answered
    before = _cached_before(baseline, use.input_tokens)
    truth = baseline.cost_in_picos(
        input_tokens=use.input_tokens, cached_tokens=before, output_tokens=use.output_tokens
    )
    known = facts.cached_unknown == 0
    lost = None
    if known and baseline.cached_share_of_input > 0:
        lost = max(0, before - use.cached_tokens) * _cache_discount(baseline)
    failed_requests = facts.failed.paid[currency]
    working = facts.worked.paid[currency] + facts.unmeasured.paid[currency]
    all_tokens = use.tokens + facts.failed.tokens
    failed_gpus = (
        round_half_even(Fraction(working * facts.failed.tokens, all_tokens)) if all_tokens else 0
    )
    answers = facts.token_costs[currency] - failed_requests + working - failed_gpus
    failed = failed_requests + failed_gpus + _more_than_before(facts, baseline, currency)
    missing = facts.open_requests + facts.worked.open_entries + facts.unmeasured.open_entries
    is_open = bool(missing) or (no_gpus and all_tokens > 0)
    return DayResult(
        day=facts.day,
        requests=use.requests,
        input_tokens=use.input_tokens,
        output_tokens=use.output_tokens,
        cached_tokens=use.cached_tokens if known else None,
        cached_before=before,
        old_cost=truth + (lost or 0),
        answers=answers or (None if is_open else 0),
        idle=facts.waited.paid[currency] or (None if facts.waited.open_entries else 0),
        failed=failed or (None if is_open and facts.failed.requests else 0),
        lost_cache=lost,
    )


def _cached_before(baseline: CostBaseline, input_tokens: int) -> int:
    return round_half_even(Fraction(baseline.cached_share_of_input) * input_tokens)


def _cache_discount(baseline: CostBaseline) -> int:
    if baseline.cached_input_micros is None:
        return 0
    return max(0, baseline.input_micros - baseline.cached_input_micros)


def _more_than_before(facts: DayFacts, baseline: CostBaseline, currency: str) -> int:
    """What the answers of other models cost more than the old model would have. When they cost
    less, that is no work of this line, so it does not make its saving larger."""
    use = facts.instead
    if not use.requests:
        return 0
    old = baseline.cost_in_picos(
        input_tokens=use.input_tokens,
        cached_tokens=_cached_before(baseline, use.input_tokens),
        output_tokens=use.output_tokens,
    )
    return max(0, use.paid[currency] - old)


# --- What making the model cost ----------------------------------------------------------------------


def part_of(total: int, number: int, months: int) -> int:
    """The part for month ``number`` of ``months``. All of them add up to the total exactly."""
    return total * number // months - total * (number - 1) // months


def _made(facts: LineFacts, currency: str) -> Iterator[MadePart]:
    for made in facts.made:
        number = _months_between(made.month, facts.month) + 1
        total = made.paid.get(currency, 0)
        if total and 1 <= number <= facts.spread_months:
            yield MadePart(
                kind=MADE[made.activity],
                paid_in=made.month,
                total=total,
                part=part_of(total, number, facts.spread_months),
                number=number,
                later=total - total * number // facts.spread_months,
            )


def _months_between(start: Month, end: Month) -> int:
    return (end.year - start.year) * 12 + end.number - start.number


# --- The statement ----------------------------------------------------------------------------------


def _sum(amounts: Iterable[int | None]) -> int | None:
    """None when there is nothing but amounts that nobody knows."""
    found = list(amounts)
    return sum(it or 0 for it in found) or (None if None in found else 0)


def _statement(
    facts: LineFacts,
    currency: str,
    days: Sequence[DayResult],
    made: Sequence[MadePart],
    used: Sequence[DayFacts],
    first_day: date,
    baseline: CostBaseline,
    is_over: bool,
) -> NetSaving:
    old_cost, answers = sum(it.old_cost for it in days), _sum(it.answers for it in days)
    parts = list(_deductions(facts, currency, days, made, used, baseline))
    largest = max(abs(it or 0) for it in (old_cost, answers, *(amount for _, amount, _ in parts)))
    step = CENT if largest >= UNIT else PICOS_PER_MICRO

    def rounded(picos: int | None) -> Money:
        return Money.from_picos(round_half_even(Fraction(picos or 0, step)) * step, currency)

    deductions = tuple(
        Deduction(kind=kind, amount=None if amount is None else rounded(amount), detail=detail)
        for kind, amount, detail in parts
    )
    gross = rounded(old_cost) - rounded(answers)
    net = gross
    for one in deductions:
        if one.amount is not None:
            net = net - one.amount
    requests = sum(it.requests for it in days)
    caveats = tuple(_caveats(facts, currency, used, first_day))
    is_at_most = any(it.real_saving is RealSaving.LOWER for it in caveats)
    return NetSaving(
        line_id=facts.line_id,
        month=str(facts.month),
        state=SavingState.REPORTED,
        reason=_in_words(net, requests, is_at_most),
        is_over=is_over,
        requests=requests,
        old_cost=rounded(old_cost),
        answers_cost=None if answers is None else rounded(answers),
        gross=gross,
        deductions=deductions,
        net=net,
        caveats=caveats,
    )


def _in_words(net: Money, requests: int, is_at_most: bool) -> str:
    if net.total_picos > 0:
        most = "at most " if is_at_most else ""
        said = f"The tuned model saved {most}{net.show()} after all costs."
    elif net.total_picos < 0:
        least = "at least " if is_at_most else ""
        said = f"The tuned model cost {least}{(-net).show()} more than the model before it."
    else:
        said = "The tuned model saved nothing, and cost nothing more."
    return said if requests else f"{said} It answered no request in this month."


def _deductions(
    facts: LineFacts,
    currency: str,
    days: Sequence[DayResult],
    made: Sequence[MadePart],
    used: Sequence[DayFacts],
    baseline: CostBaseline,
) -> Iterator[tuple[DeductionKind, int | None, str]]:
    for kind in MADE.values():
        parts = [it for it in made if it.kind is kind]
        missing = sum(it.open_entries for it in facts.made if MADE[it.activity] is kind)
        if missing and not parts:
            yield kind, None, f"{_count(missing, 'cost')} {_have(missing)} no price yet."
        elif parts or kind is DeductionKind.TRAINING:
            said = _made_in_words(facts, currency, parts)
            if missing:
                said += f" {_count(missing, 'cost')} {_have(missing)} no price yet."
            yield kind, sum(it.part for it in parts), said
    yield DeductionKind.IDLE_GPUS, *_idle(facts, days, used)
    yield DeductionKind.FAILED_ANSWERS, _sum(it.failed for it in days), _failed_in_words(used)
    yield DeductionKind.LOST_CACHE, *_lost_cache(days, baseline)


def _made_in_words(facts: LineFacts, currency: str, parts: Sequence[MadePart]) -> str:
    months = facts.spread_months
    rule = (
        "It counts in the month in which it was paid."
        if months == 1
        else f"It is spread over {months} months, from the month in which it was paid."
    )
    if not parts:
        since = "this month" if months == 1 else f"the last {months} months"
        return f"Nothing was paid for it in {since}. {rule}"
    earlier = [it for it in parts if it.paid_in != facts.month]
    said = [rule]
    if earlier:
        names = list(dict.fromkeys(it.paid_in.words for it in earlier))
        said.append(f"A part of it was paid earlier: {', '.join(names)}.")
    if later := sum(it.later for it in parts):
        said.append(f"Later months still carry {Money.from_picos(later, currency).show()}.")
    return " ".join(said)


def _idle(
    facts: LineFacts, days: Sequence[DayResult], used: Sequence[DayFacts]
) -> tuple[int | None, str]:
    waited = sum(it.waited.seconds for it in used)
    worked = sum(it.worked.seconds for it in used)
    unmeasured = sum(it.unmeasured.seconds for it in used)
    if not waited + worked + unmeasured:
        if facts.own_gpus:
            return None, "The ledger has no GPU time for this model line."
        return 0, "This model line had no GPUs of its own."
    if not waited + worked:
        return None, (
            "The model server does not say how long the GPUs waited. All of their cost is in the "
            "cost of the answers."
        )
    said = f"The GPUs waited for {_hours(waited)} of {_hours(waited + worked)} hours."
    if unmeasured:
        said += (
            f" For {_hours(unmeasured)} more hours nobody measured it. Their cost is in the cost of "
            "the answers."
        )
    amount = _sum(it.idle for it in days)
    if amount is None:
        said += " This time has no price yet."
    elif any(it.waited.open_entries for it in used):
        said += " A part of this time has no price yet."
    return amount, said


def _failed_in_words(used: Sequence[DayFacts]) -> str:
    failed = sum(it.failed.requests for it in used)
    instead = sum(it.instead.requests for it in used)
    if not failed + instead:
        return "No request failed."
    said = []
    if failed:
        said.append(
            f"{_count(failed, 'request')} failed or broke off. They count with their share of the "
            "tokens."
        )
    if instead:
        said.append(
            f"Another model answered {_count(instead, 'request')} instead. What it cost more than "
            "the old model counts here."
        )
    return " ".join(said)


def _lost_cache(days: Sequence[DayResult], baseline: CostBaseline) -> tuple[int | None, str]:
    if baseline.cached_share_of_input == 0:
        return None, (
            "The baseline has no cached tokens: either there were none, or the provider did not "
            "report them. If the old model used a cache, the real net saving is lower."
        )
    if _cache_discount(baseline) == 0:
        return 0, "Cached input was no cheaper with the old model."
    with_use = [it for it in days if it.input_tokens]
    known = [it for it in with_use if it.cached_tokens is not None]
    if with_use and not known:
        return None, (
            "The model server does not report cached tokens. The old cost already has the lower "
            "price for them, so the net saving is right."
        )
    tokens = sum(it.input_tokens for it in known)
    before = _percent(sum(it.cached_before for it in known), tokens)
    now = _percent(sum(it.cached_tokens or 0 for it in known), tokens)
    said = (
        f"The old model read {before} of the input from its cache, at a lower price. The tuned "
        f"model read {now}."
        if tokens
        else "There was no input."
    )
    if len(known) < len(with_use):
        said += (
            f" On {len(with_use) - len(known)} of {len(with_use)} days the model server did not "
            "report it."
        )
    return sum(it.lost_cache or 0 for it in known), said


def _caveats(
    facts: LineFacts, currency: str, used: Sequence[DayFacts], first_day: date
) -> Iterator[SavingCaveat]:
    if first_day > facts.month.start.date():
        yield SavingCaveat(
            text=f"It counts from {day_in_words(first_day)}, the day of the baseline. Requests and "
            "costs before that day are left out on both sides.",
            real_saving=RealSaving.THE_SAME,
        )
    if open_entries := sum(it.open_entries for it in used) + sum(
        it.open_entries for it in facts.made
    ):
        yield SavingCaveat(
            text=f"{_count(open_entries, 'cost')} of this model line {_have(open_entries)} no "
            "price yet, so this is missing here.",
            real_saving=RealSaving.LOWER,
        )
    if other := _other_currencies(facts, currency, used):
        amounts = ", ".join(Money.from_picos(sum_, code).show() for code, sum_ in other)
        yield SavingCaveat(
            text=f"Costs in another currency than the baseline are missing here: {amounts}.",
            real_saving=RealSaving.LOWER,
        )
    free = sum(it.free_seconds for day in used for it in (day.worked, day.waited, day.unmeasured))
    if free:
        yield SavingCaveat(
            text=f"{_hours(free)} GPU hours have no price, so they count as zero. Add a price for "
            "an hour in the price book.",
            real_saving=RealSaving.LOWER,
        )
    if _gpus_are_missing(facts):
        yield SavingCaveat(
            text="The ledger has no GPU time for this model line, so what the model server cost is "
            "missing here.",
            real_saving=RealSaving.LOWER,
        )
    if without := sum(it.answered.without_tokens for it in used):
        yield SavingCaveat(
            text=f"For {_count(without, 'answer')} nobody counted the tokens. What they would have "
            "cost before is missing here.",
            real_saving=RealSaving.HIGHER,
        )
    if unpriced := sum(it.instead.without_price for it in used):
        yield SavingCaveat(
            text=f"{_count(unpriced, 'answer')} that another model gave instead {_have(unpriced)} "
            f"no price in {currency}.",
            real_saving=RealSaving.LOWER,
        )
    if facts.instead_not_listed:
        yield SavingCaveat(
            text=f"{_count(facts.instead_not_listed, 'answer')} came from another model after an "
            "error, and the log does not say any more which model line had the error. What they "
            "cost more is missing here.",
            real_saving=RealSaving.LOWER,
        )


def _other_currencies(
    facts: LineFacts, currency: str, used: Iterable[DayFacts]
) -> list[tuple[str, int]]:
    """Only costs that this month would carry."""
    found: Counter[str] = Counter()
    for day in used:
        for paid in (day.token_costs, day.worked.paid, day.waited.paid, day.unmeasured.paid):
            found.update(paid)
    for made in facts.made:
        number = _months_between(made.month, facts.month) + 1
        if 1 <= number <= facts.spread_months:
            found.update(
                {
                    code: part_of(sum_, number, facts.spread_months)
                    for code, sum_ in made.paid.items()
                }
            )
    return sorted((code, sum_) for code, sum_ in found.items() if code != currency and sum_)


def _hours(seconds: int) -> str:
    return f"{round_half_even(Fraction(seconds, 360)) / 10:,.1f}"


def _percent(part: int, whole: int) -> str:
    return f"{round_half_even(Fraction(part * 1000, whole)) / 10:g}%" if whole else "0%"


def _count(number: int, what: str) -> str:
    return f"{number:,} {what}{'' if number == 1 else 's'}"


def _have(number: int) -> str:
    return "has" if number == 1 else "have"
