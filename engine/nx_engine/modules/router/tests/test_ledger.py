"""Each request costs in the log what the ledger of `cost` says. Every price is made up."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from nx_engine.contracts.cost import (
    THIS_COMPUTER,
    Activity,
    Basis,
    CostError,
    CostFilter,
    GroupBy,
)
from nx_engine.contracts.pricing import Money
from nx_engine.contracts.router import DecisionFilter
from nx_engine.fakes.pricing import (
    SAMPLE_DIRECT,
    SAMPLE_LARGE,
    SAMPLE_OPEN,
    SAMPLE_REGION,
    SAMPLE_UNPRICED,
)
from nx_engine.fakes.projects import CLAIMS_LINE_ID
from nx_engine.fakes.registry import LIVE_VERSION_ID
from nx_engine.modules.router.models import GATEWAY_ROW, GatewayRow

from .support import World
from .test_log import NOW, item

BEFORE_THE_CHANGE = datetime(2026, 11, 30, 23, 59, 59, tzinfo=UTC)


@pytest.fixture(autouse=True)
def ready(world: World) -> None:
    world.router.change_listen(17860, network_access=False)


def paid(world: World, model_id: str = SAMPLE_LARGE, path: str | None = SAMPLE_DIRECT) -> str:
    return world.add_model(model_id=model_id, price_path=path)


def used(number: int, target_id: str | None, at: datetime = NOW, **values: Any) -> dict[str, Any]:
    tokens = {"input_tokens": 1_000, "output_tokens": 100}
    return item(number, at, target_id=target_id, **(tokens | values))


def costs(world: World, *entries: dict[str, Any]) -> list[Money | None]:
    return [world.router.get_decision(entry["id"]).cost for entry in entries]


def dollars(amount: str) -> Money:
    return Money.from_decimal(Decimal(amount), "USD")


def test_the_price_at_the_start_of_the_request_counts(world: World) -> None:
    """The price changes at midnight, while the answer still comes."""
    model = paid(world)
    late = used(1, model, BEFORE_THE_CHANGE, total_ms=60_000, streamed=True)
    early = used(2, model, BEFORE_THE_CHANGE + timedelta(seconds=1))
    world.router.store("start-1", [late, early])
    assert costs(world, late, early) == [None, None]
    world.router.ledger.catch_up()
    # 1,000 × 5 + 100 × 25 and 1,000 × 4 + 100 × 20 dollars for 1M tokens
    assert costs(world, late, early) == [dollars("0.0075"), dollars("0.006")]
    first, second = (world.router.get_decision(e["id"]).price_id for e in (late, early))
    assert first != second


def test_cached_input_has_its_own_price(world: World) -> None:
    large, open_model = paid(world), paid(world, SAMPLE_OPEN)
    entries = [
        used(1, large, cached_input_tokens=400),
        # This price has no rate for cached input, so it counts like any other.
        used(2, open_model, cached_input_tokens=400),
        # A service that counts wrongly must not hold up the others.
        used(3, large, cached_input_tokens=5_000),
    ]
    world.router.store("start-1", entries)
    world.router.ledger.catch_up()
    # 600 × 4 + 400 × 0.40 + 100 × 20, then 1,000 × 0.15 + 100 × 0.60, then 1,000 × 0.40 + …
    assert costs(world, *entries) == [dollars("0.00456"), dollars("0.00021"), dollars("0.0024")]


def test_a_day_costs_the_same_in_both(world: World) -> None:
    world.serving.switch(CLAIMS_LINE_ID, LIVE_VERSION_ID)
    models = [paid(world), paid(world, SAMPLE_OPEN), paid(world, SAMPLE_OPEN, SAMPLE_REGION)]
    midnight = NOW.replace(hour=0, minute=0)
    entries = []
    for n in range(1, 401):
        at = midnight - timedelta(hours=1) + timedelta(minutes=4 * n)
        values = {"input_tokens": 37 * n, "output_tokens": n, "cached_input_tokens": 11 * n}
        entries.append(used(n, models[n % 3], at, agent_id=f"agent-{n % 2}", **values))
    own: dict[str, Any] = {
        "version_id": LIVE_VERSION_ID,
        "line_id": CLAIMS_LINE_ID,
        "kind": "tuned",
    }
    entries.append(used(401, LIVE_VERSION_ID, **own))
    entries.append(used(402, None, input_tokens=None, output_tokens=None, result="refused"))
    entries.append(used(403, models[0], input_tokens=None, output_tokens=None, result="failed"))
    world.router.store("start-1", entries)
    world.router.ledger.catch_up()

    end = midnight + timedelta(days=1)
    where = DecisionFilter(since=midnight, until=end)
    rows = [row.cost for row in world.router.usage(where) if row.cost is not None]
    ledger = world.cost.totals(
        GroupBy.AGENT, CostFilter(activity=Activity.SERVING, start=midnight, end=end)
    )
    assert [r for r in rows if r.total_picos] == list(ledger.total.amounts)
    assert ledger.total.amounts[0].total_picos > 0
    assert ledger.total.open_entries == 0
    counted = sum(row.requests for row in world.router.usage(where))
    # The refused request and the one without an answer used nothing.
    assert ledger.total.entries == counted - 2
    # Per agent it is the same, so a budget of an agent sees the same amount.
    for row in ledger.rows:
        mine = DecisionFilter(since=midnight, until=end, agent_id=row.key)
        found = [r.cost for r in world.router.usage(mine) if r.cost and r.cost.total_picos]
        assert found == list(row.amounts)

    (entry,) = world.cost.entries(CostFilter(line_id=CLAIMS_LINE_ID)).items
    assert (entry.entry.path, entry.entry.item) == (THIS_COMPUTER, LIVE_VERSION_ID)


def test_without_a_price_the_cost_is_not_known(world: World) -> None:
    """It is never zero. The ledger keeps it as an open entry."""
    entries = [used(1, paid(world, SAMPLE_UNPRICED)), used(2, paid(world, path=None))]
    world.router.store("start-1", entries)
    world.router.ledger.catch_up()
    assert costs(world, *entries) == [None, None]
    assert world.cost.totals(GroupBy.NOTHING).total.open_entries == 2


def test_a_correction_reaches_the_log(world: World) -> None:
    entries = [used(1, paid(world)), used(2, paid(world, SAMPLE_UNPRICED)), used(3, paid(world))]
    world.router.store("start-1", entries)
    world.router.ledger.catch_up()
    first, second, _ = world.cost.entries().items
    world.cost.correct(first.id, dollars("0.05"), "Sample: the bill says so")
    world.cost.correct(second.id, dollars("0.01"), "Sample: the price is known now")
    world.cost.correct(first.id, dollars("0.04"), "Sample: a discount")
    world.router.ledger.catch_up()
    world.router.ledger.catch_up()
    assert costs(world, *entries) == [dollars("0.04"), dollars("0.01"), dollars("0.006")]
    total = world.cost.totals(GroupBy.NOTHING).total.amounts
    assert [row.cost for row in world.router.usage()] == list(total)


def test_a_crash_between_the_two_counts_nothing_twice(world: World) -> None:
    entries = [used(n, paid(world)) for n in (1, 2)]
    world.router.store("start-1", entries)
    world.router.ledger.catch_up()
    with world.database.session() as session:
        session.get_one(GatewayRow, GATEWAY_ROW).ledger_position = 0
    after = world.service()
    assert after.ledger.waiting() == 2
    after.ledger.catch_up()
    assert after.ledger.waiting() == 0
    assert world.cost.totals(GroupBy.NOTHING).total.entries == 2
    assert costs(world, *entries) == [dollars("0.006")] * 2


def test_a_ledger_that_cannot_be_written_gets_the_rest_later(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    entries = [used(n, paid(world)) for n in (1, 2, 3)]
    world.router.store("start-1", entries)
    record, calls = world.cost.record, 0

    def fails_at_the_second(entry: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("Sample: the disk is full")
        return record(entry)

    monkeypatch.setattr(world.cost, "record", fails_at_the_second)
    with pytest.raises(OSError, match="disk"):
        world.router.ledger.catch_up()
    assert world.router.ledger.waiting() == 2
    world.router.ledger.catch_up()
    assert costs(world, *entries) == [dollars("0.006")] * 3


def test_a_refusal_does_not_hold_up_the_others(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    entries = [used(n, paid(world)) for n in (1, 2)]
    world.router.store("start-1", entries)
    record = world.cost.record

    def refuses(entry: Any) -> Any:
        if entry.key == entries[0]["id"]:
            raise CostError("sample", "Sample: refused.", "Nothing to do.")
        return record(entry)

    monkeypatch.setattr(world.cost, "record", refuses)
    world.router.ledger.catch_up()
    assert costs(world, *entries) == [None, dollars("0.006")]


def test_an_estimated_answer_is_marked_in_the_ledger(world: World) -> None:
    entry = used(1, paid(world), usage_estimated=True, result="cancelled")
    world.router.store("start-1", [entry])
    world.router.ledger.catch_up()
    assert world.cost.entries().items[0].basis is Basis.ESTIMATED
    found = world.router.get_decision(entry["id"])
    assert (found.usage_estimated, found.cost) == (True, dollars("0.006"))


def test_old_entries_wait_for_the_ledger_before_they_are_summed_up(world: World) -> None:
    old = used(1, paid(world), NOW - timedelta(days=200))
    world.router.store("start-1", [old])
    world.now = NOW
    assert world.router.history.summarise() == 0
    world.router.ledger.catch_up()
    assert world.router.history.summarise() == 1
    # 200 days ago this price was not known, so the sum says so.
    assert [row.cost for row in world.router.usage()] == [None]
