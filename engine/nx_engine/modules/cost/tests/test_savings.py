"""Net savings (FIN-3). Every number, model and price here is made up."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from nx_engine.contracts.cost import (
    THIS_COMPUTER,
    Activity,
    CostError,
    CostFilter,
    Deduction,
    DeductionKind,
    GroupBy,
    NetSaving,
    RealSaving,
    SavingState,
)
from nx_engine.contracts.pricing import Money
from nx_engine.contracts.router import Result
from nx_engine.core import db
from nx_engine.fakes.projects import CLAIMS_LINE_ID, FRAUD_LINE_ID, SERVICE_LINE_ID
from nx_engine.modules.cost.finance.month import Month
from nx_engine.modules.cost.savings.service import add_up

from .savings_world import DECEMBER, LINES, SavingsWorld, baseline, in_usd, read_month

AUTUMN = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)


@pytest.fixture
def world(workspace: db.Database) -> SavingsWorld:
    return SavingsWorld()


def usd(units: str) -> Money:
    return Money.from_decimal(units, "USD")


def part(saving: NetSaving, kind: DeductionKind) -> Deduction:
    return next(one for one in saving.deductions if one.kind is kind)


def adds_up(saving: NetSaving) -> bool:
    assert saving.old_cost and saving.gross and saving.net
    left = saving.old_cost - (saving.answers_cost or usd("0"))
    assert left == saving.gross
    for one in saving.deductions:
        if one.amount is not None:
            left = left - one.amount
    return left == saving.net


# --- The month that was worked out by hand -----------------------------------------------------------


@pytest.fixture
def december(world: SavingsWorld) -> tuple[SavingsWorld, dict[str, Any]]:
    given = read_month()
    world.play(given)
    return world, given["result_by_hand_usd"]


def test_a_full_month_gives_what_was_worked_out_by_hand(
    december: tuple[SavingsWorld, dict[str, Any]],
) -> None:
    world, by_hand = december
    for name in ("claims", "fraud"):
        expected = by_hand[name]
        saving = world.cost.savings(LINES[name], "2026-12")
        assert saving.state is SavingState.REPORTED
        own = ("old_cost", "answers_cost", "gross", "net")
        assert {it: getattr(saving, it) for it in own} == in_usd(expected, own)
        kinds = [it for it in expected if it not in own]
        assert {it.kind.value: it.amount for it in saving.deductions} == in_usd(expected, kinds)
        assert adds_up(saving)
        assert saving.is_over and not saving.is_at_most


def test_the_loss_comes_first_and_the_sum_is_the_sum_of_the_rows(
    december: tuple[SavingsWorld, dict[str, Any]],
) -> None:
    world, by_hand = december
    found = world.savings.of_month(DECEMBER)
    assert [it.line.id for it in found.lines] == [FRAUD_LINE_ID, CLAIMS_LINE_ID]
    [total] = found.sums
    assert total.lines == 2
    assert total.old_cost == usd(by_hand["all"]["old_cost"])
    assert total.answers_cost == usd(by_hand["all"]["answers_cost"])
    assert total.gross == usd(by_hand["all"]["gross"])
    assert total.net == usd(by_hand["all"]["net"])
    left = total.gross
    for _, amount in total.deductions:
        left = left - (amount or usd("0"))
    assert left == total.net


def test_every_cost_of_the_line_is_in_the_statement_once(
    december: tuple[SavingsWorld, dict[str, Any]],
) -> None:
    """What the ledger has for the answers is split into answers, waiting and failed ones."""
    world, _ = december
    of_line = CostFilter(line_id=CLAIMS_LINE_ID, activity=Activity.SERVING)
    in_ledger = world.cost.totals(GroupBy.NOTHING, of_line).total.amount("USD")
    saving = world.cost.savings(CLAIMS_LINE_ID, "2026-12")
    found = world.savings.of_line(CLAIMS_LINE_ID, DECEMBER)
    waited = part(saving, DeductionKind.IDLE_GPUS).amount
    failed = part(saving, DeductionKind.FAILED_ANSWERS).amount
    assert saving.answers_cost and waited and failed
    from_other_models = usd("3.60")
    assert saving.answers_cost + waited + failed - from_other_models == in_ledger
    assert len(found.days) == 31
    assert (
        sum(it.net for it in found.days) == usd("337.40").total_picos
    )  # before 7.50 for making it


def test_the_details_are_in_plain_words(december: tuple[SavingsWorld, dict[str, Any]]) -> None:
    world, _ = december
    claims = world.cost.savings(CLAIMS_LINE_ID, "2026-12")
    assert claims.reason == "The tuned model saved 329.90 USD after all costs."
    training = part(claims, DeductionKind.TRAINING).detail
    assert "spread over 12 months" in training
    assert "A part of it was paid earlier: October 2026." in training
    assert "Later months still carry 47.00 USD." in training
    assert "waited for 31.0 of 100.8 hours" in part(claims, DeductionKind.IDLE_GPUS).detail
    failed = part(claims, DeductionKind.FAILED_ANSWERS).detail
    assert "31 requests failed or broke off" in failed
    assert "Another model answered 10 requests instead" in failed
    cache = part(claims, DeductionKind.LOST_CACHE).detail
    assert "read 40% of the input from its cache" in cache and "read 10%" in cache
    fraud = world.cost.savings(FRAUD_LINE_ID, "2026-12")
    assert fraud.reason == "The tuned model cost 199.95 USD more than the model before it."


# --- Corner cases ------------------------------------------------------------------------------------


def test_training_in_an_earlier_period_is_spread_over_the_time_that_the_user_sets(
    world: SavingsWorld,
) -> None:
    world.fit.freeze(baseline(CLAIMS_LINE_ID, AUTUMN))
    world.pay(CLAIMS_LINE_ID, Activity.TRAINING, world.at(date(2026, 10, 25)), "100")

    def carried(month: str) -> Money | None:
        return part(world.cost.savings(CLAIMS_LINE_ID, month), DeductionKind.TRAINING).amount

    assert carried("2026-12") == usd("8.33")
    world.savings.set_spread(3)
    assert [carried(month) for month in ("2026-10", "2026-11", "2026-12")] == [
        usd("33.33"),
        usd("33.33"),
        usd("33.33"),
    ]
    assert carried("2027-01") == usd("0")
    [made] = world.savings.of_line(CLAIMS_LINE_ID, DECEMBER).made
    assert (made.number, made.later) == (3, 0)
    world.savings.set_spread(1)
    december = part(world.cost.savings(CLAIMS_LINE_ID, "2026-12"), DeductionKind.TRAINING)
    assert december.amount == usd("0")
    assert "It counts in the month in which it was paid." in december.detail
    assert carried("2026-10") == usd("100")
    changes = [it for it in world.audit.entries if it.action == "cost.spread_changed"]
    assert [it.details["new_months"] for it in changes] == [3, 1]


@pytest.mark.parametrize("months", [0, 61, -1])
def test_a_spread_that_makes_no_sense_is_refused(world: SavingsWorld, months: int) -> None:
    with pytest.raises(CostError) as refused:
        world.savings.set_spread(months)
    assert refused.value.code == "cost.spread_invalid"


def test_without_a_baseline_no_saving_is_reported(world: SavingsWorld) -> None:
    world.ask(SERVICE_LINE_ID, world.at(3))
    world.serve(world.at(3), {SERVICE_LINE_ID: 1_100_000})
    [found] = world.savings.of_month(DECEMBER).lines
    saving = found.found.saving
    assert saving.state is SavingState.NO_BASELINE
    assert (saving.old_cost, saving.gross, saving.net, saving.deductions) == (None, None, None, ())
    assert "nobody has frozen" in saving.reason and saving.next_step
    assert world.savings.of_month(DECEMBER).sums == ()


def test_a_month_before_the_first_baseline_has_no_saving(world: SavingsWorld) -> None:
    world.ask(CLAIMS_LINE_ID, world.at(3))
    world.fit.freeze(baseline(CLAIMS_LINE_ID, datetime(2027, 1, 2, tzinfo=UTC)))
    saving = world.cost.savings(CLAIMS_LINE_ID, "2026-12")
    assert saving.state is SavingState.NO_BASELINE
    assert "2 January 2027" in saving.reason


def test_days_before_the_baseline_are_left_out_on_both_sides(world: SavingsWorld) -> None:
    for day in (3, 20):
        world.ask(CLAIMS_LINE_ID, world.at(day))
        world.serve(world.at(day), {CLAIMS_LINE_ID: 1_100_000})
    world.fit.freeze(baseline(CLAIMS_LINE_ID, world.at(20, 15)))
    saving = world.cost.savings(CLAIMS_LINE_ID, "2026-12")
    assert (saving.requests, saving.answers_cost) == (1, usd("4"))  # the whole day of the baseline
    assert "It counts from 20 December 2026" in saving.caveats[0].text
    assert saving.caveats[0].real_saving is RealSaving.THE_SAME


def test_each_day_is_compared_with_the_baseline_of_that_day(world: SavingsWorld) -> None:
    world.fit.freeze(baseline(CLAIMS_LINE_ID, AUTUMN, cached_share="0"))
    world.fit.freeze(
        baseline(
            CLAIMS_LINE_ID, world.at(16), number=2, rates=("1.00", None, "5.00"), cached_share="0"
        )
    )
    for day in (15, 16):
        world.ask(CLAIMS_LINE_ID, world.at(day), tokens=(1_000_000, 0, 100_000))
    old = [it.old_cost for it in world.savings.of_line(CLAIMS_LINE_ID, DECEMBER).days]
    assert old == [usd("3").total_picos, usd("1.50").total_picos]


def test_two_currencies_are_never_added_up(world: SavingsWorld) -> None:
    world.fit.freeze(baseline(CLAIMS_LINE_ID, AUTUMN, currency="EUR"))
    world.fit.freeze(baseline(CLAIMS_LINE_ID, world.at(16), number=2))
    for day in (15, 16):
        world.ask(CLAIMS_LINE_ID, world.at(day))
    world.pay(CLAIMS_LINE_ID, Activity.TRAINING, world.at(2), "120", "EUR")
    found = world.savings.of_line(CLAIMS_LINE_ID, DECEMBER)
    assert found.counted_from == date(2026, 12, 16)
    assert found.saving.requests == 1
    assert part(found.saving, DeductionKind.TRAINING).amount == usd("0")
    assert any("10.00 EUR" in it.text for it in found.saving.caveats)
    assert found.saving.is_at_most


def test_a_line_shares_the_waiting_time_in_equal_parts_and_the_work_by_tokens(
    world: SavingsWorld,
) -> None:
    lines = {CLAIMS_LINE_ID: 900, FRAUD_LINE_ID: 100, SERVICE_LINE_ID: 0}
    time = world.serve(world.at(3), lines, seconds=1000, busy=400)

    def seconds(line_id: str, idle: bool) -> int:
        chosen = CostFilter(line_id=line_id, idle=idle)
        return world.cost.totals(GroupBy.NOTHING, chosen).total.gpu_seconds

    assert [seconds(line, False) for line in lines] == [360, 40, 0]
    assert [seconds(line, True) for line in lines] == [200, 200, 200]
    again = world.cost.record_gpu_time(replace(time, lines=time.lines[::-1]))
    assert all(it.already_recorded for it in again)
    assert world.cost.totals(GroupBy.NOTHING).total.gpu_seconds == 1000


def test_a_server_that_does_not_measure_its_work_gives_no_waiting_time(
    world: SavingsWorld,
) -> None:
    world.fit.freeze(baseline(CLAIMS_LINE_ID, AUTUMN))
    world.ask(CLAIMS_LINE_ID, world.at(3))
    world.serve(world.at(3), {CLAIMS_LINE_ID: 1_100_000}, busy=None)
    unmeasured = world.cost.savings(CLAIMS_LINE_ID, "2026-12")
    waited = part(unmeasured, DeductionKind.IDLE_GPUS)
    assert waited.amount is None and "does not say how long" in waited.detail
    assert unmeasured.answers_cost == usd("4")
    world.serve(world.at(4), {CLAIMS_LINE_ID: 0}, seconds=1800, busy=0)
    waited = part(world.cost.savings(CLAIMS_LINE_ID, "2026-12"), DeductionKind.IDLE_GPUS)
    assert waited.amount == usd("2") and "For 1.0 more hours nobody measured it" in waited.detail


def test_cached_tokens_that_are_not_reported_say_not_available_and_change_no_net_saving(
    world: SavingsWorld,
) -> None:
    world.fit.freeze(baseline(CLAIMS_LINE_ID, AUTUMN))
    world.ask(CLAIMS_LINE_ID, world.at(3), tokens=(1_000_000, None, 100_000))
    not_reported = world.cost.savings(CLAIMS_LINE_ID, "2026-12")
    lost = part(not_reported, DeductionKind.LOST_CACHE)
    assert lost.amount is None and "does not report cached tokens" in lost.detail

    world.ask(FRAUD_LINE_ID, world.at(3), tokens=(1_000_000, 100_000, 100_000))
    world.fit.freeze(baseline(FRAUD_LINE_ID, AUTUMN))
    reported = world.cost.savings(FRAUD_LINE_ID, "2026-12")
    assert part(reported, DeductionKind.LOST_CACHE).amount == usd("0.45")
    assert reported.net == not_reported.net
    assert adds_up(not_reported) and adds_up(reported)


def test_a_tuned_model_with_a_better_cache_loses_nothing(world: SavingsWorld) -> None:
    world.fit.freeze(baseline(CLAIMS_LINE_ID, AUTUMN))
    world.ask(CLAIMS_LINE_ID, world.at(3), tokens=(1_000_000, 700_000, 0))
    saving = world.cost.savings(CLAIMS_LINE_ID, "2026-12")
    assert part(saving, DeductionKind.LOST_CACHE).amount == usd("0")
    assert saving.old_cost == usd("1.40")  # with the 40% of the old model, not the 70% of now


def test_gpus_without_a_price_and_without_an_entry_are_named(world: SavingsWorld) -> None:
    world.fit.freeze(baseline(CLAIMS_LINE_ID, AUTUMN))
    world.ask(CLAIMS_LINE_ID, world.at(3))
    nothing = world.cost.savings(CLAIMS_LINE_ID, "2026-12")
    assert part(nothing, DeductionKind.IDLE_GPUS).amount is None
    assert any("has no GPU time" in it.text for it in nothing.caveats) and nothing.is_at_most
    assert nothing.answers_cost is None and nothing.gross == nothing.old_cost
    assert nothing.reason.startswith("The tuned model saved at most ")
    world.serve(world.at(3), {CLAIMS_LINE_ID: 1}, busy=1800, path=THIS_COMPUTER)
    free = world.cost.savings(CLAIMS_LINE_ID, "2026-12")
    assert [it.text for it in free.caveats] == [
        "1.0 GPU hours have no price, so they count as zero. Add a price for an hour in the price "
        "book."
    ]
    assert part(free, DeductionKind.IDLE_GPUS).amount == usd("0") and free.is_at_most


def test_costs_without_a_price_are_never_zero(world: SavingsWorld) -> None:
    world.fit.freeze(baseline(CLAIMS_LINE_ID, AUTUMN))
    entry = world.pay(CLAIMS_LINE_ID, Activity.TRAINING, world.at(3), None)
    saving = world.cost.savings(CLAIMS_LINE_ID, "2026-12")
    assert "1 cost of this model line has no price yet" in saving.caveats[0].text
    assert saving.is_at_most
    training = part(saving, DeductionKind.TRAINING)
    assert (training.amount, training.detail) == (None, "1 cost has no price yet.")
    world.pay(CLAIMS_LINE_ID, Activity.TRAINING, world.at(4), "24")
    training = part(world.cost.savings(CLAIMS_LINE_ID, "2026-12"), DeductionKind.TRAINING)
    assert training.amount == usd("2") and training.detail.endswith("1 cost has no price yet.")
    world.cost.correct(entry, usd("12"), "The bill came")
    saving = world.cost.savings(CLAIMS_LINE_ID, "2026-12")
    assert saving.caveats == ()
    assert part(saving, DeductionKind.TRAINING).amount == usd("3")


def test_gpus_whose_price_nobody_knows_are_not_free(world: SavingsWorld) -> None:
    """Answers, waiting and failed answers. A price for one of the hours gives a number again."""
    world.fit.freeze(baseline(CLAIMS_LINE_ID, AUTUMN))
    world.ask(CLAIMS_LINE_ID, world.at(3))
    world.ask(CLAIMS_LINE_ID, world.at(3), result=Result.INTERRUPTED)
    world.serve(world.at(3), {CLAIMS_LINE_ID: 1}, busy=1800, path="own_gpu:sample-without-price")
    saving = world.cost.savings(CLAIMS_LINE_ID, "2026-12")
    [answers, idle, failed] = [
        saving.answers_cost,
        part(saving, DeductionKind.IDLE_GPUS).amount,
        part(saving, DeductionKind.FAILED_ANSWERS).amount,
    ]
    assert (answers, idle, failed) == (None, None, None)
    assert saving.is_at_most and saving.gross == saving.old_cost
    assert part(saving, DeductionKind.IDLE_GPUS).detail.endswith("This time has no price yet.")
    [total] = add_up([saving])
    assert total.answers_cost is None and total.is_at_most
    assert dict(total.deductions)[DeductionKind.IDLE_GPUS] is None
    [day] = world.savings.line_in_month(CLAIMS_LINE_ID, DECEMBER).found.days
    assert (day.answers, day.idle, day.failed) == (None, None, None)

    world.serve(world.at(4), {CLAIMS_LINE_ID: 1}, busy=1800)
    saving = world.cost.savings(CLAIMS_LINE_ID, "2026-12")
    assert saving.answers_cost and part(saving, DeductionKind.IDLE_GPUS).amount == usd("2")
    assert part(saving, DeductionKind.IDLE_GPUS).detail.endswith(
        "A part of this time has no price yet."
    )
    assert saving.is_at_most


def test_answers_without_a_token_count_are_named(world: SavingsWorld) -> None:
    world.fit.freeze(baseline(CLAIMS_LINE_ID, AUTUMN))
    world.ask(CLAIMS_LINE_ID, world.at(3), tokens=None)
    [caveat] = world.cost.savings(CLAIMS_LINE_ID, "2026-12").caveats
    assert "For 1 answer nobody counted the tokens" in caveat.text
    assert caveat.real_saving is RealSaving.HIGHER


def test_a_cheaper_model_that_helps_out_does_not_make_the_saving_larger(
    world: SavingsWorld,
) -> None:
    world.fit.freeze(baseline(CLAIMS_LINE_ID, AUTUMN, rates=("90.00", None, "90.00")))
    world.ask(
        None,
        world.at(3),
        result=Result.ANSWERED_BY_FALLBACK,
        tokens=(100_000, 0, 10_000),
        instead_of=CLAIMS_LINE_ID,
    )
    saving = world.cost.savings(CLAIMS_LINE_ID, "2026-12")
    failed = part(saving, DeductionKind.FAILED_ANSWERS)
    assert failed.amount == usd("0") and "Another model answered 1 request instead" in failed.detail


def test_old_entries_of_the_log_are_missed_and_named(world: SavingsWorld) -> None:
    """After 90 days the router keeps sums only, and they do not say which line had the error."""
    world.fit.freeze(baseline(CLAIMS_LINE_ID, AUTUMN))
    world.ask(CLAIMS_LINE_ID, world.at(3))
    world.serve(world.at(3), {CLAIMS_LINE_ID: 1})
    world.ask(
        None,
        world.at(4),
        result=Result.ANSWERED_BY_FALLBACK,
        tokens=(100_000, 0, 10_000),
        instead_of=CLAIMS_LINE_ID,
    )
    assert world.router is not None
    listed = world.router.list_decisions
    world.router.list_decisions = lambda where=None, **page: replace(  # type: ignore[method-assign]
        listed(where, **page), items=(), next_cursor=None
    )
    saving = world.cost.savings(CLAIMS_LINE_ID, "2026-12")
    assert any(
        "1 answer came from another model after an error" in it.text for it in saving.caveats
    )
    assert saving.is_at_most


def test_without_the_router_nobody_knows_what_was_answered(world: SavingsWorld) -> None:
    world.fit.freeze(baseline(CLAIMS_LINE_ID, AUTUMN))
    world.pay(CLAIMS_LINE_ID, Activity.TRAINING, world.at(3), "12")
    world.router = None
    saving = world.cost.savings(CLAIMS_LINE_ID, "2026-12")
    assert saving.state is SavingState.TRAFFIC_UNKNOWN and saving.net is None
    assert "router is switched off" in saving.reason


def test_a_line_that_was_trained_and_answers_nothing_is_a_loss(world: SavingsWorld) -> None:
    world.fit.freeze(baseline(CLAIMS_LINE_ID, AUTUMN))
    world.pay(CLAIMS_LINE_ID, Activity.TRAINING, world.at(3), "12")
    saving = world.cost.savings(CLAIMS_LINE_ID, "2026-12")
    assert saving.net == usd("-1")
    assert saving.reason.endswith("It answered no request in this month.")


def test_tiny_amounts_keep_their_digits(world: SavingsWorld) -> None:
    """Rounded to cents, a first test with ten requests would show nothing at all."""
    world.fit.freeze(baseline(CLAIMS_LINE_ID, AUTUMN))
    world.ask(CLAIMS_LINE_ID, world.at(3), tokens=(1_000, 100, 100))
    world.serve(world.at(3), {CLAIMS_LINE_ID: 1_100}, seconds=1, busy=1)
    saving = world.cost.savings(CLAIMS_LINE_ID, "2026-12")
    assert saving.old_cost == usd("0.00285") and adds_up(saving)


def test_a_month_that_still_runs_counts_up_to_now(world: SavingsWorld) -> None:
    world.now = world.at(20)
    world.fit.freeze(baseline(CLAIMS_LINE_ID, AUTUMN))
    world.ask(CLAIMS_LINE_ID, world.at(3))
    found = world.savings.of_month(DECEMBER)
    assert not found.is_over and not found.lines[0].found.saving.is_over
    with pytest.raises(CostError) as refused:
        world.savings.of_month(Month(2027, 1))
    assert refused.value.code == "cost.month_not_begun"


def test_the_failed_requests_can_be_opened(world: SavingsWorld) -> None:
    failed = world.ask(CLAIMS_LINE_ID, world.at(3), result=Result.FAILED, tokens=None)
    world.ask(CLAIMS_LINE_ID, world.at(4))
    rows, cursor = world.savings.failed_requests(CLAIMS_LINE_ID, DECEMBER, None, 50)
    assert ([it.id for it in rows], cursor) == ([failed.id], None)
    world.router = None
    assert world.savings.failed_requests(CLAIMS_LINE_ID, DECEMBER, None, 50) == ((), None)


def test_a_deleted_line_is_named_and_has_no_saving(world: SavingsWorld) -> None:
    gone = "01900000-0000-7000-8000-00000000dead"
    world.pay(gone, Activity.TRAINING, world.at(3) - timedelta(days=2), "12")
    [found] = world.savings.of_month(DECEMBER).lines
    assert found.line.id == gone and found.project is None
    assert found.found.saving.state is SavingState.NO_BASELINE
