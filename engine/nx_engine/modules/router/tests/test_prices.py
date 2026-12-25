"""What each way to an answer costs, with exact numbers. Every price here is made up."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.cost import THIS_COMPUTER
from nx_engine.contracts.evaluation import GateStatus, Subject
from nx_engine.contracts.pricing import GpuPrice, Money, PurchasePath, TokenPrice, TokenRates
from nx_engine.contracts.router import Decision, RouteRequest, RouterError, RouterNotFoundError
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.fakes.pricing import (
    SAMPLE_DIRECT,
    SAMPLE_GPU,
    SAMPLE_GPU_PRICES,
    SAMPLE_OWN_GPU,
    SAMPLE_REGION,
    SAMPLE_TOKEN_PRICES,
)
from nx_engine.fakes.projects import CLAIMS_LINE_ID
from nx_engine.fakes.registry import LIVE_VERSION_ID
from nx_engine.modules.router.own_gpus import THIS_COMPUTERS_GPUS, GpuPlan, GpuPlanError
from nx_engine.modules.router.price_paths import PricedPath, Size, SizeError, SizeSource
from nx_engine.modules.router.targets import LINE

from .support import World
from .test_log import NOW, item
from .test_policy import CLAIMS, activate, live_version, policy, rule

PLAN = GpuPlan(gpu=SAMPLE_GPU, gpu_count=2, hours_per_day=24, tokens_per_day=96_000_000)
SIZE = Size(input_tokens=1_000, cached_input_tokens=0, output_tokens=100)
URL = "/api/v1/router"


@pytest.fixture(autouse=True)
def ready(world: World) -> None:
    world.now = NOW
    world.router.change_listen(17860, network_access=False)


def dollars(amount: str) -> Money:
    return Money.from_decimal(Decimal(amount), "USD")


def price(world: World, path: str, *rates: TokenRates, **values: Any) -> TokenPrice:
    """One more made-up price for the sample model of the catalogue."""
    book = world.pricing
    fields: dict[str, Any] = {
        "id": f"01900000-0000-7000-8000-0000000007{len(book._token_prices):02d}",
        "path": PurchasePath.parse(path),
        "model": OPEN_STUDENT_ID,
        "rates": rates,
    }
    added = replace(SAMPLE_TOKEN_PRICES[3], **(fields | values))
    book._token_prices = (*book._token_prices, added)
    return added


def gpu_price(world: World, path: str = THIS_COMPUTER, **values: Any) -> GpuPrice:
    added = replace(SAMPLE_GPU_PRICES[0], path=PurchasePath.parse(path), **values)
    world.pricing._gpu_prices = (*world.pricing._gpu_prices, added)
    return added


def named(paths: Sequence[PricedPath], name: str) -> PricedPath:
    (found,) = [path for path in paths if path.name == name]
    return found


def ask(world: World, agent_id: str, at: datetime = NOW) -> Decision:
    world.now = at
    world.router.targets.forget_checks()
    return world.router.decide(
        RouteRequest(agent_id=agent_id, task=CLAIMS, input_tokens=1_000, max_output_tokens=100)
    )


# Own GPUs


def test_the_hours_are_spread_over_the_expected_tokens(world: World) -> None:
    model = world.add_model(price_path=SAMPLE_OWN_GPU)
    assert world.router.targets.gpus.price(model, SAMPLE_OWN_GPU) is None
    world.router.set_own_gpus(model, PLAN)
    found = world.router.targets.gpus.price(model, SAMPLE_OWN_GPU)
    assert found is not None
    assert found.rate is not None
    # 2 GPUs × 24 hours × 4 dollars = 192 dollars for 96M tokens
    assert found.rate.per_million == dollars("2")
    assert found.rate.assumptions == "2 GPUs for 24 hours, for 96,000,000 tokens."
    assert (found.is_measured, found.use, found.full_use) == (False, None, None)
    assert "router.own_gpus_changed" in [e.action for e in world.security.audit.entries]


def test_measured_tokens_replace_the_expected_ones(world: World) -> None:
    """The first day is not a full one, and today is not over. Two days count."""
    model = world.add_model(price_path=SAMPLE_OWN_GPU)
    day = datetime(2026, 12, 23, tzinfo=UTC)
    minutes_10 = {"total_ms": 600_000}
    big = {"input_tokens": 900_000, "output_tokens": 100_000, "target_id": model}
    entries = [
        item(1, day - timedelta(hours=9), **big, **minutes_10),
        # Two that overlap by five minutes, one inside of them, and one alone: 30 minutes.
        item(2, day + timedelta(hours=10), **big, **minutes_10),
        item(3, day + timedelta(hours=10, minutes=5), **big, **minutes_10),
        item(4, day + timedelta(hours=10, minutes=6), **big, total_ms=60_000),
        item(5, day + timedelta(days=1, hours=12), **big, total_ms=900_000),
        item(6, NOW - timedelta(hours=1), **big, **minutes_10),
        item(7, day + timedelta(hours=11), **(big | {"target_id": "another"}), **minutes_10),
    ]
    world.router.store("start-1", entries)
    world.router.set_own_gpus(model, PLAN)
    found = world.router.targets.gpus.price(model, SAMPLE_OWN_GPU)
    assert found is not None
    assert found.rate is not None
    assert found.measured is not None
    assert (found.measured.days, found.measured.requests) == (2, 4)
    assert (found.measured.tokens, found.measured.busy_seconds) == (4_000_000, 1_800)
    # 2 GPUs × 48 hours × 4 dollars = 384 dollars for 4M tokens
    assert found.rate.per_million == dollars("96")
    assert found.rate.assumptions == "2 GPUs for 48 hours, for 4,000,000 tokens."
    # Half an hour of 48: nearly idle. The same tokens at full use would cost 4 dollars.
    assert found.use == Decimal("0.0104")
    assert found.full_use is not None
    assert found.full_use.per_million == dollars("1")
    assert found.tokens_per_second == 2_222


def test_a_quiet_week_uses_the_expected_tokens_again(world: World) -> None:
    model = world.add_model(price_path=SAMPLE_OWN_GPU)
    old = item(1, NOW - timedelta(days=20), target_id=model, input_tokens=5, output_tokens=5)
    world.router.store("start-1", [old])
    world.router.set_own_gpus(model, PLAN)
    found = world.router.targets.gpus.price(model, SAMPLE_OWN_GPU)
    assert found is not None
    assert found.rate is not None
    assert found.measured is not None
    assert (found.measured.days, found.measured.requests, found.is_measured) == (7, 0, False)
    assert found.rate.per_million == dollars("2")


def test_a_price_for_own_gpus_stays_the_same_for_a_day(world: World) -> None:
    model = world.add_model(price_path=SAMPLE_OWN_GPU)
    used = {"target_id": model, "input_tokens": 1_000_000, "output_tokens": 0}
    world.router.store("start-1", [item(1, NOW - timedelta(days=3), **used)])
    world.router.store("start-1", [item(2, NOW - timedelta(days=1), **used)])
    world.router.set_own_gpus(model, PLAN)
    gpus = world.router.targets.gpus
    before = gpus.price(model, SAMPLE_OWN_GPU)
    world.router.store("start-1", [item(3, NOW - timedelta(days=1), **used)])
    assert gpus.price(model, SAMPLE_OWN_GPU) == before
    world.now = NOW + timedelta(days=1)
    after = gpus.price(model, SAMPLE_OWN_GPU)
    assert before is not None
    assert after is not None
    assert before.measured is not None
    assert after.measured is not None
    assert (before.measured.tokens, after.measured.tokens) == (1_000_000, 2_000_000)


def test_models_on_this_computer_share_its_gpus(world: World) -> None:
    live_version(world)
    here = world.add_model("http://127.0.0.1:9/v1", region="local", price_path=THIS_COMPUTER)
    day = NOW - timedelta(days=1)
    tokens = {"input_tokens": 1_000_000, "output_tokens": 0}
    entries = [
        item(1, NOW - timedelta(days=4), target_id=here, **tokens),
        item(2, day, target_id=here, **tokens),
        item(3, day, target_id=LIVE_VERSION_ID, version_id=LIVE_VERSION_ID, **tokens),
        item(4, day, target_id="somewhere-else", **tokens),
    ]
    world.router.store("start-1", entries)

    def is_free() -> list[bool]:
        world.router.targets.forget_checks()
        names = (here, f"{LINE}{CLAIMS_LINE_ID}")
        return [world.router.targets.resolve(name).target.is_free for name in names]

    # Without an entry they cost nothing extra. A price for its GPU alone changes nothing.
    gpu_price(world)
    assert is_free() == [True, True]
    world.router.set_own_gpus(THIS_COMPUTERS_GPUS, replace(PLAN, gpu_count=1))
    assert is_free() == [False, False]
    found = world.router.targets.gpus.price(THIS_COMPUTERS_GPUS, THIS_COMPUTER)
    assert found is not None
    assert found.measured is not None
    assert (found.measured.days, found.measured.tokens) == (3, 2_000_000)
    assert found.rate is not None
    # 72 hours × 4 dollars for 2M tokens
    assert found.rate.per_million == dollars("144")
    world.router.set_own_gpus(THIS_COMPUTERS_GPUS, None)
    assert is_free() == [True, True]
    with pytest.raises(RouterNotFoundError):
        world.router.set_own_gpus(THIS_COMPUTERS_GPUS, None)


@pytest.mark.parametrize(
    "wrong", [{"gpu": " "}, {"gpu_count": 0}, {"hours_per_day": 25}, {"tokens_per_day": 0}]
)
def test_impossible_hours_are_refused(world: World, wrong: dict[str, Any]) -> None:
    with pytest.raises(GpuPlanError):
        world.router.set_own_gpus(THIS_COMPUTERS_GPUS, replace(PLAN, **wrong))


def test_only_a_model_on_own_gpus_has_hours(world: World) -> None:
    model = world.add_model(price_path=SAMPLE_DIRECT)
    with pytest.raises(GpuPlanError, match="not paid as an own GPU"):
        world.router.set_own_gpus(model, PLAN)
    with pytest.raises(RouterNotFoundError):
        world.router.set_own_gpus("nobody", PLAN)


# The choice of the router


def test_the_router_compares_own_gpus_with_other_ways(world: World) -> None:
    """It takes what is cheaper at the time of the request, also when a price changes."""
    world.evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model(OPEN_STUDENT_ID))
    price(world, SAMPLE_DIRECT, TokenRates(3_000_000, 3_000_000))
    price(world, SAMPLE_DIRECT, TokenRates(1_000_000, 1_000_000), starts_on=date(2026, 12, 26))
    direct = world.add_model(name="Sample: Direct", price_path=SAMPLE_DIRECT)
    own = world.add_model(name="Sample: Own GPUs", price_path=SAMPLE_OWN_GPU)
    agent = world.add_agent(direct)
    activate(world, policy(rule("Claims", direct, own, tasks=(CLAIMS,))))
    # Nobody entered the hours yet, so the price is not known and the way comes second.
    unknown = ask(world, agent)
    assert unknown.target_id == direct
    assert [c.reason_code for c in unknown.candidates][1] == "router.price_unknown"
    assert "price is not known" in unknown.candidates[1].reason

    world.router.set_own_gpus(own, PLAN)
    chosen = ask(world, agent)
    assert chosen.target_id == own
    assert chosen.candidates[0].estimated_cost == dollars("0.0022")
    # The gateway knows the price of tomorrow already.
    prices = world.router.targets.resolve(direct).target.prices
    assert [p.starts_on for p in prices] == [date(2026, 12, 1), date(2026, 12, 26)]
    assert ask(world, agent, NOW + timedelta(days=1)).target_id == direct


# All ways side by side


def test_all_ways_for_one_task(world: World) -> None:
    live_version(world)
    world.evaluation.set_gate(LIVE_VERSION_ID, GateStatus.PASSED)
    world.evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model(OPEN_STUDENT_ID))
    price(world, SAMPLE_DIRECT, TokenRates(3_000_000, 15_000_000, 300_000))
    price(world, SAMPLE_REGION, TokenRates(3_300_000, 16_500_000))
    price(world, "marketplace:sample-cloud", TokenRates(3_000_000, 15_000_000))
    world.add_model(name="Sample: Direct", price_path=SAMPLE_DIRECT)
    own = world.add_model(name="Sample: Own GPUs", price_path=SAMPLE_OWN_GPU)
    world.router.set_own_gpus(own, PLAN)
    world.add_model(name="Sample: No path", price_path=None)
    world.add_model(name="Sample: Not in the book", price_path="direct:unknown")
    world.add_model(
        name="Sample: Not tested",
        model_id="sample-large",
        price_path=SAMPLE_DIRECT,
        region="us",
    )
    activate(world, policy())

    size = Size(input_tokens=1_000, cached_input_tokens=400, output_tokens=100)
    found = world.router.price_paths.compare(CLAIMS, size=size)
    ways = [(p.name, p.path, p.cost, p.is_cheapest) for p in found.paths]
    live = world.router.targets.resolve(f"{LINE}{CLAIMS_LINE_ID}").target.name
    assert ways[:2] == [
        (live, THIS_COMPUTER, dollars("0"), True),
        ("Sample: Own GPUs", SAMPLE_OWN_GPU, dollars("2.2"), False),
    ]
    direct = named(found.paths, "Sample: Direct")
    # 600 × 3 + 400 × 0.30 + 100 × 15 = 3,420 millionths, for 1,000 requests 3.42 dollars
    assert (direct.cost, direct.region, direct.can_answer) == (dollars("3.42"), "eu", True)
    assert direct.per_million == dollars("3.109091")
    # Ways that the price book knows and no service is set up for, each with its region.
    others = {p.path: p for p in found.paths if p.target_id is None}
    assert set(others) == {SAMPLE_REGION, "marketplace:sample-cloud"}
    assert others[SAMPLE_REGION].region == "eu-1"
    assert others[SAMPLE_REGION].cost == dollars("4.95")
    assert not any(p.can_answer for p in others.values())

    without = [p for p in found.paths if p.cost is None]
    assert {p.name for p in without} == {"Sample: No path", "Sample: Not in the book"}
    assert list(found.paths[-2:]) == without
    assert all(p.problem and p.next_step for p in without)
    assert named(found.paths, "Sample: Not tested").not_allowed is not None
    assert found.currencies == ["USD"]


def test_the_day_decides_which_price_counts(world: World) -> None:
    large = {"model_id": "sample-large", "price_path": SAMPLE_DIRECT}
    world.add_model(name="Sample: Large", **large)
    ways = world.router.price_paths
    for day, cost in ((date(2026, 11, 30), "7.5"), (date(2026, 12, 1), "6")):
        way = named(ways.compare(on=day, size=SIZE).paths, "Sample: Large")
        assert way.cost == dollars(cost)
    early = named(ways.compare(on=date(2026, 1, 1), size=SIZE).paths, "Sample: Large")
    assert (early.cost, early.problem is not None) == (None, True)


def test_equal_prices_keep_a_fixed_order(world: World) -> None:
    price(world, SAMPLE_DIRECT, TokenRates(1_000_000, 1_000_000))
    price(world, SAMPLE_REGION, TokenRates(1_000_000, 1_000_000))
    names = ["Sample: C", "Sample: A", "Sample: B"]
    for name in names:
        world.add_model(name=name, price_path=SAMPLE_DIRECT)
    found = world.router.price_paths.compare(size=SIZE).paths
    assert [p.name for p in found if p.target_id] == sorted(names)
    assert [p.is_cheapest for p in found].count(True) == 1
    assert found == world.router.price_paths.compare(size=SIZE).paths


def test_two_currencies_are_not_compared(world: World) -> None:
    world.add_model(name="Sample: Euro", model_id="sample-euro", price_path=SAMPLE_DIRECT)
    world.add_model(name="Sample: Dollar", model_id="sample-large", price_path=SAMPLE_DIRECT)
    found = world.router.price_paths.compare(size=SIZE)
    assert found.currencies == ["EUR", "USD"]
    assert not any(p.is_cheapest for p in found.paths)


def test_the_usual_size_comes_from_the_log(world: World) -> None:
    ways = world.router.price_paths
    assert ways.compare().size.source is SizeSource.EXAMPLE
    activate(world, policy())
    tokens = [(1_000, 200, 50), (3_000, 400, 150)]
    entries = [
        item(n, task=CLAIMS, input_tokens=given, cached_input_tokens=cached, output_tokens=returned)
        for n, (given, cached, returned) in enumerate(tokens, 1)
    ]
    entries.append(item(3, task=CLAIMS, result="refused"))
    world.router.store("start-1", entries)
    size = ways.compare(CLAIMS).size
    assert (size.input_tokens, size.cached_input_tokens, size.output_tokens) == (2_000, 300, 100)
    assert (size.source, size.requests) == (SizeSource.MEASURED, 2)


def test_wrong_questions_are_refused(world: World) -> None:
    with pytest.raises(RouterError, match="knows no task"):
        world.router.price_paths.compare("something else")
    for size in (
        Size(input_tokens=0, output_tokens=0),
        Size(input_tokens=1, cached_input_tokens=2, output_tokens=1),
    ):
        with pytest.raises(SizeError):
            world.router.price_paths.compare(size=size)


def test_the_routes_for_prices(client: TestClient) -> None:
    model = {
        "name": "Sample: Own GPUs",
        "kind": "open",
        "model_id": OPEN_STUDENT_ID,
        "base_url": "https://models.example/v1",
        "upstream_model": "sample-upstream",
        "price_path": "own_gpu:sample-centre",
    }
    model_id = client.post(f"{URL}/targets", json=model).json()["target"]["id"]
    plan = {"gpu": "sample-gpu", "gpu_count": 2, "hours_per_day": 24, "tokens_per_day": 96_000_000}
    changed = client.put(f"{URL}/own-gpus/{model_id}", json=plan)
    assert changed.status_code == 200, changed.text
    # The real price book has no such GPU, and says what to do.
    assert changed.json()["price"]["per_million"] is None
    assert changed.json()["price"]["next_step"]
    new_price = {
        "item": "sample-gpu",
        "path": "own_gpu:sample-centre",
        "currency": "USD",
        "starts_on": "2026-01-01",
        "read_on": "2026-01-01",
        "source_note": "Made up for a test",
        "hourly": "4.00",
    }
    added = client.post("/api/v1/pricing/prices", json=new_price)
    assert added.status_code == 201, added.text
    computer, own = client.get(f"{URL}/own-gpus").json()
    assert (computer["id"], computer["path"], computer["price"]) == ("local", THIS_COMPUTER, None)
    assert own["price"]["per_million"] == {"amount_micros": "2000000", "currency": "USD"}
    assert (own["price"]["paid_hours"], own["price"]["tokens"]) == (24, 96_000_000)

    wanted = {"input_tokens": 1_000, "output_tokens": 100}
    found = client.get(f"{URL}/prices", params=wanted).json()
    (way,) = [p for p in found["paths"] if p["name"] == "Sample: Own GPUs"]
    assert way["cost"] == {"amount_micros": "2200000", "currency": "USD"}
    assert (way["path_kind"], way["provider"]) == ("own_gpu", "sample-centre")
    assert client.get(f"{URL}/prices", params={"task": "nobody"}).status_code == 400
    assert client.delete(f"{URL}/own-gpus/{model_id}").status_code == 204
    assert client.delete(f"{URL}/own-gpus/{model_id}").status_code == 404
