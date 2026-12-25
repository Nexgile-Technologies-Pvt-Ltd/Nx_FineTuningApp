"""The real ledger, on a SQLite file."""

from __future__ import annotations

import itertools
import random
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError, OperationalError

from nx_engine.contracts.cost import (
    BUDGET_ALERT,
    ENTRY_RECORDED,
    Activity,
    Budget,
    BudgetAction,
    BudgetPeriod,
    BudgetScope,
    Cost,
    CostEntry,
    CostFilter,
    CostScope,
    CostSource,
    GroupBy,
    LedgerEntry,
    SourceKind,
)
from nx_engine.contracts.pricing import GpuUsage, Money, TokenUsage
from nx_engine.contracts.security import AuditUnavailableError
from nx_engine.core import db
from nx_engine.core.modules import all_modules
from nx_engine.fakes.cost import FakeCost
from nx_engine.fakes.pricing import (
    SAMPLE_DIRECT,
    SAMPLE_GPU,
    SAMPLE_LARGE,
    SAMPLE_NOW,
    SAMPLE_OWN_GPU,
    SAMPLE_SMALL,
    SAMPLE_TOKEN_PRICES,
    SAMPLE_UNPRICED,
    FakePricing,
)
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID, FakeProjects
from nx_engine.fakes.security import FakeAudit
from nx_engine.modules.cost.service import CostService
from nx_engine.modules.cost.tests.contract_suite import (
    SERVING,
    TODAY,
    CostContractSuite,
    budget,
    request,
    usd,
)


@contextmanager
def workspace_at(file: Path) -> Iterator[None]:
    """Open a workspace in this file, with the tables that the migrations make."""
    database = db.Database(file)

    @event.listens_for(database.engine, "connect")
    def fast(connection: Any, _: Any) -> None:
        connection.execute("PRAGMA synchronous = OFF")  # no test here cuts the power

    database.migrate([module for module in all_modules() if module.name == "cost"])
    db.use(database)
    try:
        yield
    finally:
        db.use(None)
        database.close()


@dataclass
class World:
    """The real service in the open workspace, with stand-ins around it."""

    pricing: FakePricing = field(default_factory=FakePricing)
    audit: FakeAudit = field(default_factory=FakeAudit)
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    now: datetime = SAMPLE_NOW
    name: str = "id"

    def __post_init__(self) -> None:
        numbers = itertools.count(1)
        self.cost = CostService(
            self.pricing,
            FakeProjects(),
            self.audit,
            now=lambda: self.now,
            new_id=lambda: f"{self.name}-{next(numbers):06d}",
            publish=lambda topic, data: self.events.append((topic, data)),
        )


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    with workspace_at(tmp_path / "kosten é.db"):
        yield World()


class TestCostService(CostContractSuite):
    @pytest.fixture
    def ledger(self, world: World) -> Cost:
        return world.cost


# the ledger


def test_the_database_refuses_to_change_or_delete_an_entry(world: World) -> None:
    world.cost.record(request("r1"))
    for statement in ("UPDATE cost_entries SET amount_micros = 1", "DELETE FROM cost_entries"):
        with pytest.raises(DBAPIError, match="never changes"), db.session() as session:
            session.execute(text(statement))
    assert world.cost.totals(GroupBy.NOTHING).total.amounts == (usd("4"),)


def test_business_unit_and_cost_centre_come_from_the_project(world: World) -> None:
    scope = CostScope(activity=Activity.GENERATION, line_id=CLAIMS_LINE_ID)
    first = world.cost.record(replace(request("r1"), scope=scope))
    owner = first.entry.entry.scope
    assert owner.project_id == CLAIMS_PROJECT_ID
    assert (owner.business_unit, owner.cost_centre) == ("Sample Insurance", "CC-0000")
    assert world.cost.record(replace(request("r1"), scope=scope)).already_recorded


def test_a_cost_without_its_project_is_kept(world: World) -> None:
    world.cost.record(request("r1"))  # the project "p1" does not exist
    totals = world.cost.totals(GroupBy.BUSINESS_UNIT)
    assert [row.key for row in totals.rows] == [None]
    assert totals.total.amounts == (usd("4"),)


def test_a_job_that_fails_halfway_keeps_its_cost_so_far(world: World) -> None:
    """The worker sends one entry for each part of the run, so a crash loses at most one part."""
    for part in range(3):
        world.cost.record(
            CostEntry(
                key=f"j1-part{part}",
                occurred_at=TODAY + timedelta(minutes=10 * part),
                scope=CostScope(activity=Activity.TRAINING, project_id="p1", job_id="j1"),
                source=CostSource(SourceKind.JOB, "j1"),
                item=SAMPLE_GPU,
                path=SAMPLE_OWN_GPU,
                usage=GpuUsage(1, 600),
            )
        )
    (row,) = world.cost.totals(GroupBy.JOB).rows
    assert (row.key, row.gpu_seconds) == ("j1", 1_800)
    # a third of an hour has no exact decimal, so each part rounds at a millionth of a micro-unit
    assert row.amount("USD").rounded() == usd("2")


def test_a_thousand_tiny_amounts_are_not_rounded(world: World) -> None:
    for number in range(1_000):
        world.cost.record(replace(request(f"r{number}", 1), item=SAMPLE_SMALL))
    total = world.cost.totals(GroupBy.NOTHING).total
    assert total.amounts == (Money(100, "USD"),)  # 1,000 × a tenth of a micro-unit


def new_price(world: World, micros: int, starts_on: date, replaces: str | None = None) -> None:
    """The price book gets another price for the large sample model."""
    base = next(p for p in SAMPLE_TOKEN_PRICES if p.model == SAMPLE_LARGE)
    rates = (replace(base.rates[0], input_micros=micros),)
    price = replace(base, id="new-price", rates=rates, starts_on=starts_on, replaces=replaces)
    book = tuple(p for p in world.pricing._token_prices if p.id != replaces)
    world.pricing._token_prices = (*book, price)
    world.cost.on_prices_changed({"price_id": "new-price", "replaces": replaces})


def test_a_price_correction_adds_the_difference_and_the_old_total_stays(world: World) -> None:
    first = world.cost.record(request("r1")).entry
    before = world.now
    world.now += timedelta(days=1)
    new_price(world, 3_000_000, date(2026, 12, 1), replaces=first.price_id)

    total = world.cost.totals(GroupBy.NOTHING).total
    assert total.amounts == (usd("3"),)
    assert (total.entries, total.input_tokens) == (1, 1_000_000)
    old = world.cost.totals(GroupBy.NOTHING, CostFilter(known_at=before)).total
    assert old.amounts == (usd("4"),)

    correction = world.cost.entries().items[-1]
    assert (correction.corrects, correction.amount) == (first.id, usd("-1"))
    assert correction.price_id == "new-price"
    assert "corrected" in correction.notes[0]
    assert "cost.entries_repriced" in world.audit.actions()
    assert world.cost.reprice(SAMPLE_LARGE, SAMPLE_DIRECT) == 0


def test_an_amount_that_a_person_set_is_not_repriced(world: World) -> None:
    first = world.cost.record(request("r1")).entry
    world.cost.correct(first.id, usd("3.50"), "The bill says so")
    new_price(world, 1_000_000, date(2026, 12, 1), replaces=first.price_id)
    assert world.cost.totals(GroupBy.NOTHING).total.amounts == (usd("3.50"),)


def test_a_price_that_becomes_known_closes_open_entries(world: World) -> None:
    before = world.now
    world.cost.record(replace(request("r1"), item=SAMPLE_UNPRICED))
    base = next(p for p in SAMPLE_TOKEN_PRICES if p.model == SAMPLE_LARGE)
    world.now += timedelta(hours=1)
    world.pricing._token_prices += (replace(base, id="late", model=SAMPLE_UNPRICED),)
    world.cost.on_prices_changed({"price_id": "late"})
    total = world.cost.totals(GroupBy.NOTHING).total
    assert (total.amounts, total.open_entries) == ((usd("5"),), 0)
    old = world.cost.totals(GroupBy.NOTHING, CostFilter(known_at=before)).total
    assert (old.amounts, old.open_entries) == ((), 1)


def test_a_price_change_for_the_future_leaves_the_past_alone(world: World) -> None:
    world.cost.record(request("r1"))
    new_price(world, 1_000_000, date(2027, 1, 1))
    assert world.cost.totals(GroupBy.NOTHING).total.amounts == (usd("4"),)
    assert len(world.cost.entries().items) == 1


def test_currencies_stay_apart(world: World) -> None:
    world.cost.record(replace(request("r1"), measured_amount=Money(5, "EUR")))
    world.cost.record(replace(request("r2"), measured_amount=Money(7, "USD")))
    assert world.cost.totals(GroupBy.NOTHING).total.amounts == (Money(5, "EUR"), Money(7, "USD"))


def test_without_the_activity_log_a_correction_is_refused(world: World) -> None:
    first = world.cost.record(request("r1")).entry
    world.audit.available = False
    with pytest.raises(AuditUnavailableError):
        world.cost.correct(first.id, usd("1"), "Test")
    assert world.cost.totals(GroupBy.NOTHING).total.amounts == (usd("4"),)


NAMES = st.sampled_from([None, "a", "b", "é"])


@settings(max_examples=25, deadline=None)
@given(
    st.lists(
        st.tuples(
            st.sampled_from(list(Activity)),
            NAMES,
            NAMES,
            NAMES,
            NAMES,
            st.integers(0, 3_000_000),
            st.integers(0, 3_000_000),
            st.sampled_from([SAMPLE_LARGE, SAMPLE_SMALL, SAMPLE_UNPRICED]),
            st.integers(0, 40),
        ),
        max_size=12,
    ),
    st.randoms(use_true_random=False),
)
def test_any_split_of_the_entries_gives_the_same_total(
    tmp_path_factory: pytest.TempPathFactory,
    rows: list[tuple[Any, ...]],
    chance: random.Random,
) -> None:
    with workspace_at(tmp_path_factory.mktemp("split") / "w.db"):
        world = World()
        fake = FakeCost(now=lambda: SAMPLE_NOW)
        added: list[LedgerEntry] = []
        for number, (activity, line, job, agent, centre, t_in, t_out, item, day) in enumerate(rows):
            sent = CostEntry(
                key=f"e{number}",
                occurred_at=datetime(2026, 11, 20, tzinfo=UTC) + timedelta(days=day),
                scope=CostScope(
                    activity=activity,
                    project_id="p1",
                    line_id=line,
                    job_id=job,
                    agent_id=agent,
                    cost_centre=centre,
                ),
                source=CostSource(SourceKind.REQUEST, f"e{number}"),
                item=item,
                path=SAMPLE_DIRECT,
                usage=TokenUsage(t_in, t_out),
            )
            added.append(world.cost.record(sent).entry)
            fake.record(sent)
        for place, entry in enumerate(added):
            if chance.random() < 0.3:
                amount = Money(chance.randrange(10**7), "USD", chance.randrange(10**6))
                world.cost.correct(entry.id, amount, "Test")
                fake.correct(fake.entries(limit=200).items[place].id, amount, "Test")

        whole = world.cost.totals(GroupBy.NOTHING).total
        split = datetime(2026, 12, 1, tzinfo=UTC)
        for group_by in GroupBy:
            totals = world.cost.totals(group_by)
            # the database and the plain rules agree
            assert totals == fake.totals(group_by)
            assert totals.total == whole
            for name in ("entries", "open_entries", "input_tokens", "output_tokens"):
                assert sum(getattr(row, name) for row in totals.rows) == getattr(whole, name)
            parts = [row.amount("USD").total_picos for row in totals.rows]
            assert sum(parts) == whole.amount("USD").total_picos
            halves = [
                world.cost.totals(group_by, CostFilter(end=split)).total,
                world.cost.totals(group_by, CostFilter(start=split)).total,
            ]
            assert halves[0].amount("USD") + halves[1].amount("USD") == whole.amount("USD")


# the budgets


def alerts(world: World) -> list[int]:
    return [data["percent"] for topic, data in world.events if topic == BUDGET_ALERT]


def test_each_alert_is_sent_once(world: World) -> None:
    world.cost.set_budget(budget("10"))
    world.cost.record(request("r1", 1_500_000))  # $6.00
    assert alerts(world) == [50]
    world.cost.record(request("r2", 1))
    assert alerts(world) == [50]
    world.cost.record(request("r3", 1_500_000))
    assert alerts(world) == [50, 80, 100]


@pytest.mark.parametrize(
    ("scope", "owner", "known"),
    [
        (BudgetScope.PROJECT, "p1", {"project_id": "p1"}),
        (BudgetScope.LINE, "l1", {"line_id": "l1"}),
        (BudgetScope.JOB, "j1", {"project_id": "p1", "line_id": "l1"}),
        (BudgetScope.AGENT, "a1", {}),  # an agent can work for more than one project
    ],
)
def test_an_alert_names_the_project_of_its_budget_when_it_is_known(
    world: World, scope: BudgetScope, owner: str, known: dict[str, str]
) -> None:
    whose = CostScope(
        activity=Activity.SERVING, project_id="p1", line_id="l1", job_id="j1", agent_id="a1"
    )
    world.cost.set_budget(replace(budget("7"), scope=scope, scope_id=owner))
    world.cost.record(replace(request("r1"), scope=whose))
    [data] = [data for topic, data in world.events if topic == BUDGET_ALERT]
    assert {name: data[name] for name in data if name not in ("budget_id", "percent")} == known


def test_a_new_limit_can_send_the_alerts_again(world: World) -> None:
    world.cost.set_budget(budget("4"))
    world.cost.record(request("r1"))
    assert alerts(world) == [50, 80, 100]
    world.events.clear()
    world.cost.set_budget(budget("40"), reason="More work")
    assert alerts(world) == []
    world.cost.record(request("r2", 5_000_000))
    assert alerts(world) == [50]


def test_a_budget_counts_what_was_spent_before_it_existed(world: World) -> None:
    world.cost.record(request("r1"))
    world.cost.set_budget(budget("5"))
    assert alerts(world) == [50, 80]
    assert not world.cost.check_budget(SERVING, usd("2")).allowed


def test_raising_a_limit_is_logged_with_its_reason(world: World) -> None:
    world.cost.set_budget(budget("10"))
    world.cost.set_budget(budget("20"), reason="More claims in winter")
    entry = world.audit.search().entries[0]
    assert entry.action == "cost.budget_changed"
    assert entry.details["reason"] == "More claims in winter"
    assert (entry.details["old_limit"], entry.details["new_limit"]) == ("10.00 USD", "20.00 USD")


def test_a_cost_counts_in_the_month_in_which_it_occurred(world: World) -> None:
    world.cost.set_budget(budget("10"))
    world.now = datetime(2027, 1, 1, 0, 5, tzinfo=UTC)
    late = replace(request("r1"), occurred_at=datetime(2026, 12, 31, 23, 55, tzinfo=UTC))
    world.cost.record(late)
    ((_, january),) = world.cost.budgets(BudgetScope.PROJECT, "p1")
    assert january.spent == usd("0")
    world.now = datetime(2026, 12, 31, 23, 59, tzinfo=UTC)
    ((_, december),) = world.cost.budgets(BudgetScope.PROJECT, "p1")
    assert december.spent == usd("4")


def test_a_check_finds_the_project_of_a_line(world: World) -> None:
    world.cost.set_budget(replace(budget("1"), scope_id=CLAIMS_PROJECT_ID))
    scope = CostScope(activity=Activity.SERVING, line_id=CLAIMS_LINE_ID)
    assert world.cost.check_budget(scope, usd("2")).action is BudgetAction.STOP
    assert not world.cost.reserve(scope, usd("2"), key="r1").decision.allowed


def test_paid_work_is_refused_when_the_ledger_cannot_be_read(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> Any:
        raise OperationalError("SELECT", {}, Exception("disk I/O error"))

    def refuses_paid_work() -> bool:
        decision = world.cost.check_budget(SERVING, usd("1"))
        held = world.cost.reserve(SERVING, usd("1"), key="r1").decision
        return (decision.code, held.code) == ("ledger_unreadable", "ledger_unreadable")

    monkeypatch.setattr(db, "read_session", broken)
    monkeypatch.setattr(db, "session", broken)
    assert refuses_paid_work()
    assert world.cost.check_budget(SERVING, usd("0")).allowed
    monkeypatch.undo()
    assert world.cost.check_budget(SERVING, usd("1")).allowed
    db.use(None)  # the workspace is closed
    assert refuses_paid_work()


def test_money_held_before_a_restart_is_free_afterwards(world: World) -> None:
    world.cost.set_budget(budget("10"))
    held = world.cost.reserve(SERVING, usd("9"), key="r1")
    assert not world.cost.check_budget(SERVING, usd("9")).allowed
    after = World(name="second")
    assert after.cost.check_budget(SERVING, usd("9")).allowed
    assert after.cost.reserve(SERVING, usd("2"), key="r1").amount == usd("2")
    assert held.id is not None
    after.cost.settle(held.id, request("r1"))  # the call had survived, and its cost still counts
    ((_, state),) = after.cost.budgets(BudgetScope.PROJECT, "p1")
    assert (state.spent, state.held) == (usd("4"), usd("0"))


def test_events_only_go_out_for_what_was_saved(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    receipt = world.cost.record(request("r1"))
    assert world.events == [(ENTRY_RECORDED, {"entry_id": receipt.entry.id})]
    world.cost.record(request("r1"))
    assert len(world.events) == 1


def test_fifty_parallel_jobs_cannot_pass_one_small_budget(world: World) -> None:
    """Each job reserves $1.00 again and again, and each call really costs $0.80."""
    world.cost.set_budget(budget("20", period=BudgetPeriod.TOTAL))
    start = threading.Barrier(50)
    most_held: list[Money] = []

    def job(number: int) -> int:
        start.wait()
        calls = 0
        while True:
            key = f"job{number}-call{calls}"
            held = world.cost.reserve(SERVING, usd("1"), key=key)
            if held.id is None:
                assert held.decision.code == "budget_reached"
                return calls
            state = held.decision.budget
            assert state is not None
            most_held.append(state.spent + state.held + usd("1"))
            world.cost.settle(held.id, request(key, 200_000))
            calls += 1

    with ThreadPoolExecutor(50) as pool:
        calls = sum(pool.map(job, range(50)))

    ((_, state),) = world.cost.budgets(BudgetScope.PROJECT, "p1")
    assert max(most_held) <= usd("20")
    assert state.held == usd("0")
    assert state.spent == Money(800_000 * calls, "USD")
    assert usd("19") < state.spent <= usd("20")
    assert state.spent == world.cost.totals(GroupBy.NOTHING).total.amount("USD")


@settings(max_examples=30, deadline=None)
@given(
    st.lists(
        st.tuples(
            st.sampled_from(["record", "correct", "budget"]),
            st.integers(0, 5),
            st.integers(0, 60),
            st.integers(0, 5_000_000),
        ),
        max_size=15,
    )
)
def test_the_running_sums_always_match_the_ledger(
    tmp_path_factory: pytest.TempPathFactory, steps: list[tuple[str, int, int, int]]
) -> None:
    with workspace_at(tmp_path_factory.mktemp("sums") / "w.db"):
        world = World()
        ids: list[str] = []
        for number, (step, which, day, size) in enumerate(steps):
            if step == "record":
                entry = replace(
                    request(f"r{number}", size),
                    occurred_at=datetime(2026, 11, 1, tzinfo=UTC) + timedelta(days=day),
                    item=SAMPLE_UNPRICED if which == 0 else SAMPLE_LARGE,
                )
                ids.append(world.cost.record(entry).entry.id)
            elif step == "correct" and ids:
                world.cost.correct(ids[which % len(ids)], Money(size, "USD", day), "Test")
            elif step == "budget":
                world.cost.set_budget(budget(str(size), name=f"b{which}"), reason="Test")
        for found, state in world.cost.budgets(BudgetScope.PROJECT, "p1"):
            assert isinstance(found, Budget)
            month = CostFilter(
                start=datetime(2026, 12, 1, tzinfo=UTC), end=datetime(2027, 1, 1, tzinfo=UTC)
            )
            total = world.cost.totals(GroupBy.NOTHING, month).total
            assert (state.spent, state.open_entries) == (total.amount("USD"), total.open_entries)


def test_a_restart_keeps_everything(tmp_path: Path) -> None:
    with workspace_at(tmp_path / "w.db"):
        first = World()
        first.cost.set_budget(budget("10"))
        saved = first.cost.record(request("r1")).entry
    with workspace_at(tmp_path / "w.db"):
        again = World(name="second")
        assert again.cost.get(saved.id) == saved
        ((_, state),) = again.cost.budgets(BudgetScope.PROJECT, "p1")
        assert state.spent == usd("4")
