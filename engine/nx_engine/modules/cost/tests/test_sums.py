"""The running sums of a long ledger: every total stays the same to the last digit."""

from __future__ import annotations

import random
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import func, select

from nx_engine.contracts.cost import (
    Activity,
    CostEntry,
    CostFilter,
    CostScope,
    CostSource,
    GroupBy,
    SourceKind,
)
from nx_engine.contracts.pricing import GpuUsage, Money, TokenUsage
from nx_engine.core import db
from nx_engine.fakes.pricing import (
    SAMPLE_DIRECT,
    SAMPLE_GPU,
    SAMPLE_LARGE,
    SAMPLE_NOW,
    SAMPLE_OWN_GPU,
    SAMPLE_SMALL,
    SAMPLE_UNPRICED,
)
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.modules.cost import sums
from nx_engine.modules.cost.models import EntryRow, SummedRow, SumRow

from .contract_suite import usd
from .test_cost_service import World, world

__all__ = ["world"]

FIRST = SAMPLE_NOW - timedelta(days=3)


@pytest.fixture(autouse=True)
def small_groups(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sums, "GROUP", 20)


def fill(world: World, count: int, seed: int = 1) -> None:
    """Entries of three days, in no order of time. Some prices are unknown, and some entries are corrected."""
    rng = random.Random(seed)
    ids = []
    for number in range(count):
        scope = CostScope(
            activity=rng.choice([Activity.SERVING, Activity.GENERATION]),
            project_id=rng.choice([None, CLAIMS_PROJECT_ID]),
            line_id=rng.choice([None, CLAIMS_LINE_ID]),
            agent_id=rng.choice([None, "agent-1", "agent-2"]),
        )
        tokens = TokenUsage(rng.randrange(1, 900), rng.randrange(90))
        gpu = GpuUsage(rng.randrange(1, 3), rng.randrange(1, 900))
        of_gpu = rng.random() < 0.2
        entry = CostEntry(
            key=f"{seed}-{number}",
            occurred_at=FIRST + timedelta(minutes=rng.choice([0, 7, 59, 60, 61, 1500, 4000])),
            scope=scope,
            source=CostSource(SourceKind.REQUEST, f"request-{number}"),
            item=SAMPLE_GPU
            if of_gpu
            else rng.choice([SAMPLE_LARGE, SAMPLE_SMALL, SAMPLE_UNPRICED]),
            path=SAMPLE_OWN_GPU if of_gpu else SAMPLE_DIRECT,
            usage=gpu if of_gpu else tokens,
            usage_estimated=rng.random() < 0.3,
            idle=rng.choice([True, False]) if of_gpu else None,
        )
        ids.append(world.cost.record(entry).entry.id)
    correct(world, rng, ids)


def correct(world: World, rng: random.Random, ids: list[str]) -> None:
    for number in range(len(ids) // 3):
        # Some entries are corrected twice, and some by an amount in another currency later.
        world.cost.correct(rng.choice(ids), usd(f"0.{number + 1:04d}"), "Sample: the bill says so")


def filters() -> Iterator[CostFilter]:
    yield CostFilter()
    yield CostFilter(activity=Activity.SERVING, line_id=CLAIMS_LINE_ID)
    yield CostFilter(project_id="", agent_id="agent-1")
    yield CostFilter(idle=True)
    yield CostFilter(open_only=True)
    yield CostFilter(known_at=SAMPLE_NOW - timedelta(hours=1))
    for start in (None, FIRST, FIRST + timedelta(minutes=30), FIRST + timedelta(minutes=60)):
        yield CostFilter(end=start)
        for length in (timedelta(minutes=5), timedelta(hours=1), timedelta(hours=30), None):
            end = start + length if start is not None and length is not None else None
            yield CostFilter(start=start, end=end)


def totals(world: World) -> list[Any]:
    # An entry that was corrected twice is closed once.
    waiting = world.cost.entries(CostFilter(open_only=True), limit=200).items
    assert world.cost.totals(GroupBy.NOTHING).total.open_entries == len(waiting) > 0
    return [world.cost.totals(by, chosen) for by in GroupBy for chosen in filters()]


def add_up(world: World) -> int:
    """How far the running sums go, ten minutes later."""
    sums.catch_up(world.now + sums.SETTLED)
    with db.read_session() as session:
        row = session.get(SummedRow, sums.ONLY)
        return row.position if row is not None else 0


def test_a_total_is_the_same_with_and_without_running_sums(world: World) -> None:
    fill(world, 60)
    before = totals(world)
    # 60 entries and 20 corrections. The last group is full.
    assert add_up(world) == 80
    assert totals(world) == before
    # Entries with an old date come later, and corrections of entries that are in a sum already.
    with db.read_session() as session:
        old = list(session.scalars(select(EntryRow.id).where(EntryRow.corrects.is_(None))))
    correct(world, random.Random(5), old)
    fill(world, 30, seed=2)
    after = totals(world)
    assert after != before
    assert add_up(world) == 140
    assert totals(world) == after


def test_what_was_just_written_waits(world: World) -> None:
    """An entry with a lower number could still come from another connection."""
    fill(world, 30)
    sums.catch_up(world.now + sums.SETTLED / 2)
    with db.read_session() as session:
        assert session.scalar(select(func.count()).select_from(SumRow)) == 0


def test_a_small_ledger_has_no_running_sums(world: World) -> None:
    fill(world, 14)
    assert add_up(world) == 0


def test_a_price_that_changes_later_reaches_the_sums(world: World) -> None:
    fill(world, 60)
    assert add_up(world) == 80
    entry = next(it for it in world.cost.entries(CostFilter(open_only=True)).items)
    before = world.cost.totals(GroupBy.NOTHING).total
    world.cost.correct(entry.id, Money(7, "EUR"), "Sample: another currency")
    after = world.cost.totals(GroupBy.NOTHING).total
    assert after.open_entries == before.open_entries - 1
    assert after.entries == before.entries
    assert Money(7, "EUR") in after.amounts
