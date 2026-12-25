"""What every ledger must do. The stand-in and the real one both run these tests.

A subclass gives a ``ledger`` fixture: an empty ledger over the made-up sample prices, whose clock
stands at ``SAMPLE_NOW`` (25 December 2026).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from nx_engine.contracts.cost import (
    THIS_COMPUTER,
    Activity,
    Basis,
    Budget,
    BudgetAction,
    BudgetPeriod,
    BudgetRefusedError,
    BudgetScope,
    Cost,
    CostEntry,
    CostError,
    CostFilter,
    CostScope,
    CostSource,
    GpuLineUse,
    GpuTime,
    GroupBy,
    SourceKind,
    Spending,
    WhenReached,
)
from nx_engine.contracts.pricing import GpuUsage, Money, TokenUsage
from nx_engine.fakes.pricing import (
    SAMPLE_DIRECT,
    SAMPLE_GPU,
    SAMPLE_LARGE,
    SAMPLE_OWN_GPU,
    SAMPLE_SMALL,
    SAMPLE_UNPRICED,
)

SERVING = CostScope(activity=Activity.SERVING, project_id="p1", line_id="l1", agent_id="a1")
TRAINING = CostScope(activity=Activity.TRAINING, project_id="p1", line_id="l1", job_id="j1")
TODAY = datetime(2026, 12, 25, 8, 0, tzinfo=UTC)


def usd(units: str) -> Money:
    return Money.from_decimal(units, "USD")


def request(key: str, tokens_in: int = 1_000_000, tokens_out: int = 0) -> CostEntry:
    """A made-up request to the large sample model: $4.00 for 1M input tokens."""
    return CostEntry(
        key=key,
        occurred_at=TODAY,
        scope=SERVING,
        source=CostSource(SourceKind.REQUEST, key),
        item=SAMPLE_LARGE,
        path=SAMPLE_DIRECT,
        usage=TokenUsage(tokens_in, tokens_out),
    )


def budget(limit: str = "10", **changes: object) -> Budget:
    base = Budget(name="Claims", scope=BudgetScope.PROJECT, scope_id="p1", limit=usd(limit))
    return replace(base, **changes)  # type: ignore[arg-type]


class CostContractSuite:
    def test_it_offers_the_whole_contract(self, ledger: Cost) -> None:
        assert isinstance(ledger, Cost)

    # the ledger

    def test_the_ledger_works_out_the_amount(self, ledger: Cost) -> None:
        receipt = ledger.record(request("r1", 1_000_000, 100_000))
        assert not receipt.already_recorded
        assert receipt.entry.amount == usd("6")
        assert receipt.entry.basis is Basis.CALCULATED
        assert receipt.entry.price_id is not None
        assert ledger.get(receipt.entry.id) == receipt.entry

    def test_the_same_entry_twice_counts_once(self, ledger: Cost) -> None:
        first = ledger.record(request("r1"))
        second = ledger.record(request("r1"))
        assert second.already_recorded
        assert second.entry == first.entry
        assert ledger.totals(GroupBy.NOTHING).total.amounts == (usd("4"),)

    def test_a_key_with_other_content_is_refused(self, ledger: Cost) -> None:
        ledger.record(request("r1"))
        with pytest.raises(CostError) as refused:
            ledger.record(request("r1", 5))
        assert refused.value.code == "cost.entry_key_reused"

    def test_an_unknown_price_leaves_the_amount_open(self, ledger: Cost) -> None:
        entry = ledger.record(replace(request("r1"), item=SAMPLE_UNPRICED)).entry
        ledger.record(request("r2"))
        assert entry.amount is None and entry.is_open
        assert entry.notes
        total = ledger.totals(GroupBy.NOTHING).total
        assert total.amounts == (usd("4"),)
        assert (total.entries, total.open_entries) == (2, 1)

    def test_a_measured_amount_is_kept(self, ledger: Cost) -> None:
        entry = ledger.record(replace(request("r1"), measured_amount=usd("3.99"))).entry
        assert entry.amount == usd("3.99")
        assert entry.basis is Basis.MEASURED

    def test_an_estimate_is_labelled(self, ledger: Cost) -> None:
        entry = ledger.record(replace(request("r1"), usage_estimated=True)).entry
        assert entry.basis is Basis.ESTIMATED
        assert ledger.totals(GroupBy.NOTHING).total.estimated_entries == 1

    def test_gpu_hours(self, ledger: Cost) -> None:
        entry = CostEntry(
            key="j1-part1",
            occurred_at=TODAY,
            scope=TRAINING,
            source=CostSource(SourceKind.JOB, "j1"),
            item=SAMPLE_GPU,
            path=SAMPLE_OWN_GPU,
            usage=GpuUsage(2, 1_800),
        )
        assert ledger.record(entry).entry.amount == usd("4")
        assert ledger.totals(GroupBy.JOB).rows[0].gpu_seconds == 3_600

    def test_this_computer_without_a_price_costs_nothing_and_says_so(self, ledger: Cost) -> None:
        entry = CostEntry(
            key="j1-part1",
            occurred_at=TODAY,
            scope=TRAINING,
            source=CostSource(SourceKind.JOB, "j1"),
            item="my-own-gpu",
            path=THIS_COMPUTER,
            usage=GpuUsage(1, 7_200),
        )
        recorded = ledger.record(entry).entry
        assert recorded.amount is not None and recorded.amount.total_picos == 0
        assert "no price" in recorded.notes[0]
        total = ledger.totals(GroupBy.NOTHING).total
        assert (total.gpu_seconds, total.open_entries, total.amounts) == (7_200, 0, ())

    def test_a_correction_adds_the_difference(self, ledger: Cost) -> None:
        first = ledger.record(request("r1")).entry
        second = ledger.correct(first.id, usd("3"), "The bill says so")
        assert second.amount == usd("-1")
        assert second.corrects == first.id
        assert ledger.get(first.id) == first
        third = ledger.correct(first.id, usd("5"), "A second look at the bill")
        assert third.amount == usd("2")
        total = ledger.totals(GroupBy.NOTHING).total
        assert total.amounts == (usd("5"),)
        assert (total.entries, total.input_tokens) == (1, 1_000_000)

    def test_a_correction_closes_an_open_entry(self, ledger: Cost) -> None:
        first = ledger.record(replace(request("r1"), item=SAMPLE_UNPRICED)).entry
        ledger.correct(first.id, usd("7"), "The price is known now")
        total = ledger.totals(GroupBy.NOTHING).total
        assert (total.amounts, total.open_entries) == ((usd("7"),), 0)

    def test_a_correction_needs_a_reason(self, ledger: Cost) -> None:
        first = ledger.record(request("r1")).entry
        with pytest.raises(CostError) as refused:
            ledger.correct(first.id, usd("3"), " ")
        assert refused.value.code == "cost.correction_needs_reason"

    def test_every_grouping_gives_the_same_total(self, ledger: Cost) -> None:
        ledger.record(request("r1", 1, 1))
        ledger.record(replace(request("r2", 3, 7), scope=CostScope(activity=Activity.GENERATION)))
        ledger.record(replace(request("r3", 11, 13), scope=replace(TRAINING, cost_centre="CC1")))
        ledger.record(replace(request("r4"), item=SAMPLE_UNPRICED))
        for group_by in GroupBy:
            totals = ledger.totals(group_by)
            assert totals.total == ledger.totals(GroupBy.NOTHING).total
            assert sum(row.amount("USD").total_picos for row in totals.rows) == (
                totals.total.amount("USD").total_picos
            )
            assert sum(row.entries for row in totals.rows) == 4

    def test_what_is_not_known_is_not_assigned(self, ledger: Cost) -> None:
        ledger.record(request("r1"))
        rows = ledger.totals(GroupBy.COST_CENTRE).rows
        assert [row.key for row in rows] == [None]

    def test_a_period_starts_inside_and_ends_outside(self, ledger: Cost) -> None:
        ledger.record(request("r1"))
        inside = CostFilter(start=TODAY, end=datetime(2027, 1, 1, tzinfo=UTC))
        outside = CostFilter(end=TODAY)
        assert ledger.totals(GroupBy.NOTHING, inside).total.entries == 1
        assert ledger.totals(GroupBy.NOTHING, outside).total.entries == 0

    def test_costs_that_are_not_assigned_can_be_listed(self, ledger: Cost) -> None:
        ledger.record(request("r1"))
        lone = replace(request("r2"), scope=CostScope(activity=Activity.SERVING))
        ledger.record(lone)
        found = ledger.entries(CostFilter(line_id="")).items
        assert [entry.entry.key for entry in found] == ["r2"]
        assert ledger.totals(GroupBy.NOTHING, CostFilter(line_id="l1")).total.entries == 1

    def test_costs_without_a_price_can_be_listed(self, ledger: Cost) -> None:
        ledger.record(request("r1"))
        first = ledger.record(replace(request("r2"), item=SAMPLE_UNPRICED)).entry
        ledger.record(replace(request("r3"), item=SAMPLE_UNPRICED))
        ledger.correct(first.id, usd("1"), "The bill says so")
        found = ledger.entries(CostFilter(open_only=True)).items
        assert [entry.entry.key for entry in found] == ["r3"]

    def test_pages(self, ledger: Cost) -> None:
        for number in range(5):
            ledger.record(request(f"r{number}"))
        first = ledger.entries(limit=2)
        second = ledger.entries(cursor=first.next_cursor, limit=2)
        third = ledger.entries(cursor=second.next_cursor, limit=2)
        keys = [entry.entry.key for page in (first, second, third) for entry in page.items]
        assert keys == ["r0", "r1", "r2", "r3", "r4"]
        assert third.next_cursor is None
        for wrong in ({"limit": 0}, {"limit": 201}, {"cursor": "nonsense"}):
            with pytest.raises(CostError):
                ledger.entries(**wrong)

    def test_entries_that_nobody_could_explain_are_refused(self, ledger: Cost) -> None:
        for wrong, code in (
            (replace(request("r1"), key=" "), "entry_key_missing"),
            (replace(request("r1"), usage=None), "entry_without_use"),
            (replace(request("r1"), occurred_at=datetime(2026, 12, 25)), "time_without_zone"),
        ):
            with pytest.raises(CostError) as refused:
                ledger.record(wrong)
            assert refused.value.code == f"cost.{code}"

    # the GPUs that answer

    def test_gpu_time_is_split_between_the_lines_and_counts_once(self, ledger: Cost) -> None:
        time = GpuTime(
            key="server-1",
            started_at=TODAY,
            seconds=3600,
            busy_seconds=1800,
            gpu=SAMPLE_GPU,
            path=SAMPLE_OWN_GPU,
            lines=(GpuLineUse("l1", 300), GpuLineUse("l2", 100)),
            source=CostSource(SourceKind.JOB, "server-1"),
        )
        for already_there in (False, True):
            receipts = ledger.record_gpu_time(time)
            assert [it.already_recorded for it in receipts] == [already_there] * 4
        by_line = ledger.totals(GroupBy.LINE)
        assert [it.gpu_seconds for it in by_line.rows] == [1350 + 900, 450 + 900]
        waited = ledger.totals(GroupBy.LINE, CostFilter(idle=True))
        assert [it.gpu_seconds for it in waited.rows] == [900, 900]
        assert ledger.totals(GroupBy.NOTHING).total.amounts == (usd("4"),)

    def test_only_gpus_can_wait(self, ledger: Cost) -> None:
        with pytest.raises(CostError) as refused:
            ledger.record(replace(request("r1"), idle=True))
        assert refused.value.code == "cost.idle_without_gpu"

    # the budgets

    def test_without_a_budget_everything_goes_on(self, ledger: Cost) -> None:
        assert ledger.check_budget(SERVING, usd("1000000")).allowed
        assert ledger.check_budget(SERVING, None).allowed

    def test_a_request_above_the_limit_is_refused_and_names_the_budget(self, ledger: Cost) -> None:
        ledger.set_budget(budget("10"))
        assert ledger.check_budget(SERVING, usd("10")).allowed
        decision = ledger.check_budget(SERVING, usd("10.000001"))
        assert decision.action is BudgetAction.STOP
        assert decision.code == "budget_reached"
        assert "“Claims”" in decision.reason and "10.00 USD" in decision.reason
        assert decision.next_step
        with pytest.raises(BudgetRefusedError):
            decision.require()

    def test_a_budget_is_found_by_its_id(self, ledger: Cost) -> None:
        saved = ledger.set_budget(budget("10"))
        ledger.record(request("r1"))
        assert saved.id is not None
        assert ledger.budget(saved.id) == ledger.budgets(BudgetScope.PROJECT, "p1")[0]
        assert ledger.budget("no-such-budget") is None

    def test_money_on_hold_counts_until_it_is_settled(self, ledger: Cost) -> None:
        ledger.set_budget(budget("10"))
        held = ledger.reserve(SERVING, usd("8"), key="r1")
        assert held.id is not None
        assert not ledger.reserve(SERVING, usd("8"), key="r2").decision.allowed
        ledger.settle(held.id, request("r1"))
        (_, state), *_ = ledger.budgets(BudgetScope.PROJECT, "p1")
        assert (state.spent, state.held, state.left) == (usd("4"), usd("0"), usd("6"))
        assert ledger.reserve(SERVING, usd("6"), key="r3").decision.allowed

    def test_the_same_reservation_twice_holds_once(self, ledger: Cost) -> None:
        ledger.set_budget(budget("10"))
        first = ledger.reserve(SERVING, usd("8"), key="r1")
        second = ledger.reserve(SERVING, usd("8"), key="r1")
        assert (second.id, second.amount) == (first.id, usd("8"))
        assert second.decision.allowed
        (_, state), *_ = ledger.budgets(BudgetScope.PROJECT, "p1")
        assert state.held == usd("8")

    def test_a_key_that_was_released_is_checked_again(self, ledger: Cost) -> None:
        ledger.set_budget(budget("10"))
        first = ledger.reserve(SERVING, usd("8"), key="r1")
        assert first.id is not None
        ledger.release(first.id)
        assert ledger.reserve(SERVING, usd("8"), key="r2").decision.allowed
        assert not ledger.reserve(SERVING, usd("8"), key="r1").decision.allowed

    def test_released_money_is_free_again(self, ledger: Cost) -> None:
        ledger.set_budget(budget("10"))
        held = ledger.reserve(SERVING, usd("8"), key="r1")
        assert held.id is not None
        ledger.release(held.id)
        ledger.release(held.id)
        assert ledger.check_budget(SERVING, usd("10")).allowed

    def test_an_unknown_reservation_is_refused(self, ledger: Cost) -> None:
        for call in (
            lambda: ledger.release("nothing"),
            lambda: ledger.settle("nothing", request("r1")),
        ):
            with pytest.raises(CostError) as refused:
                call()
            assert refused.value.code == "cost.reservation_not_found"

    def test_an_unknown_price_is_refused_where_a_budget_applies(self, ledger: Cost) -> None:
        ledger.set_budget(budget("10"))
        assert ledger.check_budget(SERVING, None).code == "price_unknown"

    def test_another_currency_is_refused_and_not_converted(self, ledger: Cost) -> None:
        ledger.set_budget(budget("10"))
        assert ledger.check_budget(SERVING, Money(1, "EUR")).code == "budget_other_currency"

    def test_free_work_always_goes_on(self, ledger: Cost) -> None:
        ledger.set_budget(budget("0"))
        assert ledger.check_budget(SERVING, usd("0")).allowed
        assert not ledger.check_budget(SERVING, Money(0, "USD", 1)).allowed

    def test_a_budget_covers_only_its_own_spending(self, ledger: Cost) -> None:
        ledger.set_budget(budget("1", spending=Spending.TRAINING))
        assert ledger.check_budget(SERVING, usd("5")).allowed
        assert not ledger.check_budget(TRAINING, usd("5")).allowed
        assert ledger.check_budget(replace(TRAINING, project_id="p2"), usd("5")).allowed

    def test_the_tightest_budget_decides(self, ledger: Cost) -> None:
        ledger.set_budget(budget("100"))
        ledger.set_budget(budget("5", name="Agent one", scope=BudgetScope.AGENT, scope_id="a1"))
        decision = ledger.check_budget(SERVING, usd("6"))
        assert decision.budget is not None and decision.budget.name == "Agent one"

    def test_a_cheaper_model_takes_over_and_the_limit_stays_hard(self, ledger: Cost) -> None:
        ledger.set_budget(
            budget(
                "10",
                when_reached=WhenReached.USE_CHEAPER_MODEL,
                cheaper_model=SAMPLE_SMALL,
            )
        )
        assert ledger.check_budget(SERVING, usd("8"), model=SAMPLE_LARGE).allowed
        decision = ledger.check_budget(SERVING, usd("8.01"), model=SAMPLE_LARGE)
        assert decision.action is BudgetAction.USE_CHEAPER_MODEL
        assert decision.cheaper_model == SAMPLE_SMALL
        assert ledger.check_budget(SERVING, usd("8.01"), model=SAMPLE_SMALL).allowed
        over = ledger.check_budget(SERVING, usd("10.01"), model=SAMPLE_SMALL)
        assert over.action is BudgetAction.STOP

    def test_raising_a_limit_needs_a_reason(self, ledger: Cost) -> None:
        first = ledger.set_budget(budget("10"))
        with pytest.raises(CostError) as refused:
            ledger.set_budget(budget("11"))
        assert refused.value.code == "cost.budget_raise_needs_reason"
        assert ledger.set_budget(budget("11"), reason="More claims in winter").id == first.id
        assert ledger.set_budget(budget("9")).id == first.id
        assert len(ledger.budgets(BudgetScope.PROJECT, "p1")) == 1

    def test_a_limit_below_what_was_spent(self, ledger: Cost) -> None:
        ledger.set_budget(budget("10"))
        ledger.record(request("r1"))
        ledger.set_budget(budget("3"))
        assert ledger.check_budget(SERVING, usd("1")).action is BudgetAction.STOP
        assert ledger.check_budget(SERVING, usd("1"), running=True).action is BudgetAction.ASK

    def test_last_month_does_not_count_in_a_monthly_budget(self, ledger: Cost) -> None:
        ledger.record(
            replace(request("r1"), occurred_at=datetime(2026, 11, 30, 23, 59, tzinfo=UTC))
        )
        ledger.set_budget(budget("10"))
        ledger.set_budget(budget("20", name="For ever", period=BudgetPeriod.TOTAL))
        spent = {b.name: state.spent for b, state in ledger.budgets(BudgetScope.PROJECT, "p1")}
        assert spent == {"Claims": usd("0"), "For ever": usd("5")}

    def test_budgets_that_cannot_work_are_refused(self, ledger: Cost) -> None:
        for wrong in (
            budget("-1"),
            budget("1", when_reached=WhenReached.USE_CHEAPER_MODEL),
            budget("1", switch_at_percent=0),
            replace(budget("1"), limit=Money(1, "USD", 1)),
        ):
            with pytest.raises(CostError) as refused:
                ledger.set_budget(wrong)
            assert refused.value.next_step
