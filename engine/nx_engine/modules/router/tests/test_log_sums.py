"""The running sums of a long log: every total stays the same to the last digit, whatever happens to the entries."""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from nx_gateway.ids import new_id
from nx_gateway.log import Result as GatewayResult
from sqlalchemy import delete, func, insert, select, update

from nx_engine.contracts.cost import GroupBy
from nx_engine.contracts.router import DecisionFilter, Result, UsageGroup
from nx_engine.contracts.security import DataKind
from nx_engine.fakes.pricing import SAMPLE_UNPRICED
from nx_engine.modules.router import log_queries, log_sums
from nx_engine.modules.router.log_history import DEFAULT_DAYS
from nx_engine.modules.router.log_keeper import _Month
from nx_engine.modules.router.log_sums import NAMES, locked, sums_of
from nx_engine.modules.router.models import (
    GATEWAY_ROW,
    DecisionRow,
    GatewayRow,
    LogHourRow,
    LogSumRow,
)

from .support import World
from .test_ledger import dollars, paid, used
from .test_log import NOW, decision, item, rows_of

FIRST = NOW - timedelta(days=DEFAULT_DAYS + 1)
KEYS = [new_id() for _ in range(2)]
ALL = DecisionFilter(include_tests=True)


@pytest.fixture(autouse=True)
def ready(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.router.change_listen(17860, network_access=False)
    world.now = NOW
    monkeypatch.setattr(log_sums, "GROUP", 20)


def fill(world: World, count: int, first: int = 1) -> None:
    """Requests from the last 91 days, in no order of time, with costs that need every digit."""
    rng = random.Random(first)
    items = [
        item(
            number,
            FIRST + (NOW - FIRST) * rng.choice([0.0001, 0.0002, 0.4, 0.40005, 0.9999, 1]),
            project_id=f"project-{rng.randrange(2)}",
            agent_id=f"agent-{rng.randrange(2)}",
            key_id=rng.choice([None, *KEYS]),
            task=rng.choice([None, "a", "b"]),
            is_test=rng.random() < 0.2,
            result=rng.choice([GatewayResult.ANSWERED, GatewayResult.FAILED]),
            decision=decision(unknown_task=rng.random() < 0.2),
            **(
                {"input_tokens": rng.randrange(900), "output_tokens": rng.randrange(90)}
                if rng.random() < 0.9
                else {}
            ),
        )
        for number in range(first, first + count)
    ]
    world.router.store("start-1", items)
    world.router.ledger.catch_up()
    with world.database.session() as session:
        new = select(DecisionRow).where(DecisionRow.position >= first)
        for row in session.scalars(new):
            if row.input_tokens is not None:
                row.currency = rng.choice(["USD", "EUR"])
                row.cost_micros, row.cost_picos = rng.randrange(9), rng.randrange(10**6)


def filters() -> Iterator[DecisionFilter]:
    middle = FIRST + (NOW - FIRST) * 0.4
    yield ALL
    yield DecisionFilter()
    yield DecisionFilter(project_id="project-1", task="a")
    yield DecisionFilter(results=frozenset({Result.FAILED}))
    yield DecisionFilter(unknown_task=True)
    yield DecisionFilter(user_digest="nobody")
    for since in (None, FIRST, middle, middle.replace(minute=0, second=0, microsecond=0), NOW):
        for length in (timedelta(minutes=7), timedelta(hours=1), timedelta(days=40), None):
            until = since + length if since is not None and length is not None else None
            yield DecisionFilter(since=since, until=until, include_tests=True)
            yield DecisionFilter(until=since)


def totals(world: World) -> list[Any]:
    """What everybody can ask. The hours of old entries only know full hours, so these are the same too."""
    groups = [UsageGroup.PROJECT, UsageGroup.AGENT, UsageGroup.TASK, UsageGroup.KIND]
    found: list[Any] = []
    with world.database.read_session() as session:
        for where in filters():
            found.append(log_queries.usage(session, where, groups))
            found.append(log_queries.usage(session, where, ()))
            found.append(log_queries.task_counts(session, where))
        found.append(sorted(log_queries.use_of_keys(session, KEYS, FIRST), key=str))
    return found


def summed(world: World) -> int:
    with world.database.read_session() as session:
        return session.get_one(GatewayRow, GATEWAY_ROW).summed_position


def forget_sums(world: World) -> None:
    with world.database.session() as session:
        session.query(LogSumRow).delete()
        session.get_one(GatewayRow, GATEWAY_ROW).summed_position = 0


def same_without_sums(world: World) -> bool:
    """The entries themselves say the same as the running sums."""
    with_sums = totals(world)
    forget_sums(world)
    without = totals(world)
    world.router.sums.catch_up()
    return with_sums == without


def test_a_total_is_the_same_with_and_without_running_sums(world: World) -> None:
    fill(world, 107)
    before = totals(world)
    world.router.sums.catch_up()
    # The last entries wait until there are enough for a group.
    assert summed(world) == 100
    assert rows_of(world, LogSumRow) > 0
    assert totals(world) == before
    world.router.sums.catch_up()
    assert summed(world) == 100
    # Entries with an old date come later, as after a night without the engine.
    fill(world, 30, first=108)
    after = totals(world)
    world.router.sums.catch_up()
    assert summed(world) == 120
    assert totals(world) == after != before


def test_an_entry_waits_until_the_ledger_knows_its_cost(world: World) -> None:
    world.router.store("start-1", [item(n, NOW) for n in range(1, 41)])
    world.router.sums.catch_up()
    assert summed(world) == 0
    world.router.ledger.catch_up()
    world.router.sums.catch_up()
    assert summed(world) == 40


def test_a_small_log_has_no_running_sums(world: World) -> None:
    fill(world, 19)
    world.router.sums.catch_up()
    assert (summed(world), rows_of(world, LogSumRow)) == (0, 0)


@pytest.mark.parametrize("group", [7, 10_000])
def test_old_entries_leave_the_running_sums(
    world: World, monkeypatch: pytest.MonkeyPatch, group: int
) -> None:
    fill(world, 105)
    world.router.sums.catch_up()
    everything = [world.router.usage(ALL, by=by) for by in ((), tuple(UsageGroup))]
    monkeypatch.setattr("nx_engine.modules.router.log_history.GROUP", group)
    turns = iter([True, False])
    assert world.router.history.summarise(may_go_on=lambda: next(turns, False)) > 0
    # The app was closed in the middle, and still no request counts twice.
    assert [world.router.usage(ALL, by=by) for by in ((), tuple(UsageGroup))] == everything
    world.router.history.summarise()
    assert rows_of(world, LogHourRow) > 0
    assert [world.router.usage(ALL, by=by) for by in ((), tuple(UsageGroup))] == everything
    with world.database.read_session() as session:
        assert session.scalar(select(func.min(LogSumRow.at)).where(LogSumRow.requests < 0)) is None
    assert same_without_sums(world)


def test_a_corrected_cost_is_in_the_running_sums(world: World) -> None:
    unknown = [used(n, paid(world, SAMPLE_UNPRICED)) for n in range(1, 4)]
    world.router.store("start-1", unknown + [used(n, paid(world)) for n in range(4, 41)])
    world.router.ledger.catch_up()
    world.router.sums.catch_up()
    assert summed(world) == 40
    first, *_, last = world.cost.entries().items
    world.cost.correct(first.id, dollars("0.05"), "Sample: the price is known now")
    world.cost.correct(last.id, dollars("0.04"), "Sample: a discount")
    world.router.ledger.catch_up()
    total = world.cost.totals(GroupBy.NOTHING).total.amounts
    assert [row.cost for row in world.router.usage() if row.cost] == list(total)
    assert sum(row.requests for row in world.router.usage()) == 40
    assert same_without_sums(world)


def test_a_month_that_was_deleted_is_in_no_sum(world: World) -> None:
    fill(world, 60)
    world.router.sums.catch_up()
    keeper = world.router.log_keeper
    for project in ("project-0", "project-1"):
        for found in list(keeper.older_than(DataKind.LOG, NOW, project_id=project)):
            assert any("sums" in it for it in keeper.left_of(found))
            keeper.delete(found)
            assert keeper.left_of(found) == []
    assert same_without_sums(world)


def test_a_deletion_that_was_stopped_goes_on(world: World) -> None:
    """The app ended when the entries were gone and their sums were not."""
    fill(world, 60)
    world.router.sums.catch_up()
    keeper = world.router.log_keeper
    [first, *_] = found = list(keeper.older_than(DataKind.LOG, NOW, project_id="project-0"))
    with world.database.session() as session:
        month = _Month.of(first)
        session.execute(delete(DecisionRow).where(month.has(DecisionRow)))
    again = list(keeper.older_than(DataKind.LOG, NOW, project_id="project-0"))
    assert [it.id for it in again] == [it.id for it in found]
    keeper.delete(first)
    assert same_without_sums(world)


def test_an_entry_that_goes_at_the_same_moment_counts_once(world: World) -> None:
    fill(world, 40)
    before = [world.router.usage(ALL, by=by) for by in ((), tuple(UsageGroup))]
    adding = threading.Thread(target=world.router.sums.catch_up)
    with world.database.session() as session:
        locked(session)
        adding.start()
        time.sleep(0.3)
        assert adding.is_alive(), "it waits until the entries have gone"
        some = DecisionRow.position <= 5
        session.execute(insert(LogHourRow).from_select(NAMES, sums_of(some)))
        session.execute(delete(DecisionRow).where(some))
    adding.join()
    assert summed(world) == 40
    assert [world.router.usage(ALL, by=by) for by in ((), tuple(UsageGroup))] == before


def test_a_long_log_is_not_read_entry_by_entry(world: World) -> None:
    fill(world, 100)
    world.router.sums.catch_up()
    with world.database.session() as session:
        # Nobody else changes entries. If the total read them, it would see this.
        session.execute(update(DecisionRow).values(input_tokens=10**9))
    assert all(row.input_tokens < 10**6 for row in world.router.usage(ALL))
