"""Budgets of the ledger, which the gateway keeps without asking anybody."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from nx_gateway.budgets import Tally
from nx_gateway.decide import Book, Decision
from nx_gateway.journal import Journal
from nx_gateway.log import Entry
from nx_gateway.runtime import Runtime
from nx_gateway.settings import Budgets, Bundle, Settings, Target

from .conftest import Gateway, Models, target, until
from .standin import StandIn
from .test_decide import MODELS, NOW, ask, book, model, of, price, rule

BILLION = 10**9  # picos: with the prices below, 1,000 tokens in to the model "eu" cost two


def budget(limit: int, used: int = 0, **values: Any) -> dict[str, Any]:
    owner = {} if values.keys() & {"project_id", "line_id"} else {"agent_id": "agent"}
    fields = {"name": "Sample: Claims", "currency": "USD", "month": "2026-12"}
    return {"id": "budget", "limit_picos": limit, "used_picos": used} | fields | owner | values


def with_budgets(book: Book, *budgets: dict[str, Any] | None) -> Book:
    """None: the ledger cannot be read."""
    each = {"each": budgets} if None not in budgets else None
    document = book.settings.model_dump(mode="json", by_alias=True) | {"budgets": each}
    return Book(Settings.model_validate(document))


def decided(*budgets: dict[str, Any] | None, **rules: Any) -> Decision:
    fields = {"choose": "in_order"} | rules
    names = fields.pop("candidates", ("eu", "cheap"))
    return ask(with_budgets(book(rules=[rule(*names, **fields)]), *budgets))


# Which model


def test_what_is_too_expensive_falls_out_and_the_next_model_answers() -> None:
    assert decided(budget(2 * BILLION)).plan[0] == "eu"
    decision = decided(budget(2 * BILLION - 1))
    assert decision.plan == ("cheap",)
    assert of(decision, "eu").reason_code == "router.budget_reached"
    assert "“Sample: eu”" in decision.reason
    # What is used already counts, and so does what other requests may still cost.
    assert decided(budget(4 * BILLION, used=2 * BILLION)).plan[0] == "eu"
    assert decided(budget(4 * BILLION, used=2 * BILLION + 1)).plan == ("cheap",)


def test_a_used_budget_only_leaves_what_costs_nothing() -> None:
    decision = decided(budget(0), candidates=("eu", "cheap", "tuned"))
    assert decision.plan == ("tuned",)
    assert decided(budget(0)).plan == ()

    by_the_hour = [{**m, "paid_by_the_hour": m["id"] == "eu"} for m in MODELS]
    paid = with_budgets(book(targets=by_the_hour, rules=[rule("eu")]), budget(0))
    assert ask(paid).plan == ("eu",)


@pytest.mark.parametrize("owner", [{"project_id": "p"}, {"line_id": "line-1"}])
def test_budgets_of_the_project_and_the_model_line_count_too(owner: dict[str, Any]) -> None:
    models = [{**m, "line_id": "line-1"} if m["id"] == "eu" else m for m in MODELS]
    here = book(targets=models, rules=[rule("eu", "cheap", choose="in_order")])
    assert ask(with_budgets(here, budget(BILLION, **owner))).plan[0] == "cheap"
    other: dict[str, Any] = dict.fromkeys(owner, "another")
    assert ask(with_budgets(here, budget(0, **other))).plan[0] == "eu"


def test_near_the_limit_only_the_cheaper_model_answers() -> None:
    models = [{**m, "model_id": f"sample-{m['id']}"} for m in MODELS]
    here = book(targets=models, rules=[rule("eu", "cheap", choose="in_order")])
    switch = {"switch_at_picos": 80 * BILLION, "cheaper_model": "sample-cheap"}
    assert ask(with_budgets(here, budget(100 * BILLION, 78 * BILLION, **switch))).plan[0] == "eu"
    decision = ask(with_budgets(here, budget(100 * BILLION, 79 * BILLION, **switch)))
    assert decision.plan == ("cheap",)
    assert of(decision, "eu").reason_code == "router.budget_switch"
    assert ask(with_budgets(here, budget(100 * BILLION, 100 * BILLION, **switch))).plan == ()


def test_a_budget_needs_a_price_in_its_own_currency() -> None:
    decision = decided(budget(BILLION), candidates=("unpriced", "tuned"))
    assert of(decision, "unpriced").reason_code == "router.budget_needs_price"
    decision = decided(budget(BILLION, currency="EUR"))
    assert of(decision, "cheap").reason_code == "router.budget_other_currency"
    assert decision.plan == ()
    # Without a budget, neither of the two matters.
    assert decided().plan == ("eu", "cheap", "usual")


def test_when_nobody_knows_the_budgets_only_free_models_answer() -> None:
    decision = decided(None, candidates=("eu", "tuned"))
    assert decision.plan == ("tuned",)
    assert of(decision, "eu").reason_code == "router.budget_unknown"


def test_a_new_month_starts_with_nothing_used() -> None:
    here = with_budgets(book(rules=[rule("eu")]), budget(2 * BILLION, 2 * BILLION))
    last, first = datetime(2026, 12, 31, 23, 59, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC)
    assert ask(here, at=last).plan == ()
    assert ask(here, at=first).plan[0] == "eu"
    for_good = with_budgets(book(rules=[rule("eu")]), budget(2 * BILLION, 1, month=None))
    assert ask(for_good, at=first).plan == ()


# What the gateway adds to the amounts of the ledger

EU = Target.model_validate(model("eu", prices=[price(2_000_000)]))


def entry(name: str, at: datetime = NOW, tokens: int | None = 1_000) -> Entry:
    return Entry(
        id=name,
        at=at,
        operation="chat/completions",
        agent_id="agent",
        project_id="p",
        target_id="eu",
        input_tokens=tokens,
        output_tokens=0,
    )


def amounts(*budgets: dict[str, Any], up_to: tuple[str, int] | None = None) -> Budgets:
    instance, number = up_to or (None, 0)
    return Budgets.model_validate(
        {"each": budgets, "counted_instance": instance, "counted_number": number}
    )


def test_open_requests_hold_their_estimate_and_then_count_what_they_used() -> None:
    tally = Tally("start")
    tally.apply(amounts(budget(0, used=7)))
    one = entry("one")
    tally.hold(one, EU, 5 * BILLION)
    assert tally.used(NOW) == {"budget": 7 + 5 * BILLION}
    tally.hold(one, EU, 3 * BILLION)  # another model of the plan
    assert tally.used(NOW) == {"budget": 7 + 3 * BILLION}
    tally.add(one, EU, "start", 1)
    assert tally.used(NOW) == {"budget": 7 + 2 * BILLION}

    gone = entry("two", tokens=None)  # it never got an answer
    tally.hold(gone, EU, 5 * BILLION)
    tally.add(gone, EU, "start", 2)
    assert tally.used(NOW) == {"budget": 7 + 2 * BILLION}


def test_what_the_ledger_has_counted_is_not_counted_twice() -> None:
    tally = Tally("start")
    tally.apply(amounts(budget(0)))
    for number in (1, 2, 3):
        tally.add(entry(str(number)), EU, "start", number)
    tally.hold(entry("open"), EU, BILLION)
    tally.apply(amounts(budget(0, used=4 * BILLION), up_to=("start", 2)))
    assert tally.used(NOW) == {"budget": (4 + 2 + 1) * BILLION}
    # The ledger cannot be read, so everything stays as it is.
    tally.apply(None)
    assert tally.used(NOW) == {"budget": (4 + 2 + 1) * BILLION}
    # A start that nobody knows here says nothing about these entries.
    tally.apply(amounts(budget(0, used=4 * BILLION), up_to=("another", 9)))
    assert tally.used(NOW) == {"budget": (4 + 2 + 1) * BILLION}


def test_each_month_counts_on_its_own() -> None:
    tally = Tally("start")
    tally.apply(amounts(budget(0, used=BILLION), budget(0, used=BILLION, id="all", month=None)))
    january = NOW + timedelta(days=10)
    tally.add(entry("one", january), EU, "start", 1)
    assert tally.used(NOW) == {"budget": BILLION, "all": 3 * BILLION}
    assert tally.used(january) == {"budget": 2 * BILLION, "all": 3 * BILLION}


# Through the gateway. The stand-in reports 12 tokens in and 5 out.


def with_price(limit: int, **values: Any) -> dict[str, Any]:
    """22 micro-dollars for each answer of the stand-in."""
    prices = [price(1_000_000, 2_000_000)]
    return {
        "budgets": {"each": [budget(limit, agent_id="agent-1", month=None, **values)]},
        "prices": prices,
    }


def use(gateway: Gateway, limit: int, **values: Any) -> None:
    fields = with_price(limit, **values)
    gateway.document["budgets"] = fields["budgets"]
    gateway.document["targets"][0]["prices"] = fields["prices"]
    gateway.apply()


REAL_COST = 22 * 10**6


@pytest.mark.anyio
async def test_a_used_budget_is_no_reason_to_try_again(gateway: Gateway, standin: StandIn) -> None:
    use(gateway, 90 * 10**6)  # three answers cost 66, and the next request may cost 27
    answers = [await gateway.ask(max_tokens=5) for _ in range(5)]
    assert [a.status_code for a in answers] == [200, 200, 200, 429, 429]
    refused = answers[-1]
    assert refused.json()["error"]["code"] == "router.budget_reached"
    assert refused.json()["error"]["type"] == "insufficient_quota"
    assert refused.headers["x-should-retry"] == "false"
    assert "Sample: Claims" in refused.json()["error"]["message"]
    assert len(standin.requests) == 3
    # The other agent has no budget.
    other = {"authorization": "Bearer nx-another-sample-key-for-tests"}
    path = "/agents/service/v1/chat/completions"
    body = {"model": "auto", "messages": []}
    assert (await gateway.http.post(path, json=body, headers=other)).status_code == 200


@pytest.mark.anyio
async def test_many_requests_at_once_never_pass_the_budget(
    gateway: Gateway, standin: StandIn
) -> None:
    """300 callers at the same moment, while the ledger sends new amounts in between."""
    limit = 1_000 * 10**6
    use(gateway, limit)
    standin.plan.wait_seconds = 0.2
    log, done = gateway.runtime.log, False

    async def ledger() -> None:
        while not done:
            await asyncio.sleep(0.01)
            # Everything up to here cost the same, so the ledger is easy to play.
            counted = log._last
            answered = sum(b'"answered"' in c for _, c in log._now.entries if _ <= counted)
            use(gateway, limit, used=answered * REAL_COST)
            gateway.document["budgets"] |= {
                "counted_instance": log.instance,
                "counted_number": counted,
            }
            gateway.apply()

    counting = asyncio.create_task(ledger())
    answers = await asyncio.gather(*(gateway.ask(max_tokens=20) for _ in range(300)))
    done = True
    await counting
    codes = [a.status_code for a in answers]
    assert sorted(set(codes)) == [200, 429]
    spent = codes.count(200) * REAL_COST
    assert spent <= limit
    assert len(standin.requests) == codes.count(200)
    await until(lambda: standin.open == 0)
    assert gateway.runtime.tally.used(datetime.now(UTC)) == {"budget": spent}


@pytest.mark.anyio
async def test_a_fallback_holds_the_price_of_the_model_that_works(
    gateway: Gateway, standin: StandIn, models: Models
) -> None:
    second, address = await models.start("second")
    dear = target("target-2", address, line_id=None, prices=[price(50_000_000, 50_000_000)])
    use(gateway, 10**12)
    gateway.document["targets"].append(dear)
    policy = {
        "version_id": "v",
        "number": 1,
        "tasks": ["triage"],
        "rules": [rule("target-1", "target-2", choose="in_order")],
    }
    for one in gateway.document["targets"]:
        one["proofs"] = [{"task": "triage"}]
    gateway.change(policy=policy, fallback={"repeats": 0})
    standin.plan.status, second.plan.wait_seconds = 500, 0.3
    asking = asyncio.create_task(gateway.ask(model="triage", max_tokens=1_000))
    await until(lambda: second.open == 1)
    assert gateway.runtime.tally.used(datetime.now(UTC))["budget"] > 1_000 * 50 * 10**6
    assert (await asking).status_code == 200
    assert gateway.runtime.tally.used(datetime.now(UTC)) == {"budget": 17 * 50 * 10**6}


@pytest.mark.anyio
async def test_a_gateway_that_starts_without_the_engine_still_knows_what_was_spent(
    tmp_path: Path,
) -> None:
    document = {
        "schema": "nx.gateway/v1",
        "targets": [model("eu", prices=[price(2_000_000)])],
        "agents": [{"id": "agent", "slug": "a", "name": "A", "project_id": "p", "target_id": "eu"}],
        "budgets": {"each": [budget(0, used=BILLION)]},
    }
    first = Runtime()
    first.apply(Bundle(settings=Settings.model_validate(document)))
    await first.log.open(Journal(tmp_path, first.log.instance))
    first.recover()
    for name in ("one", "two"):
        first.log.add(entry(name))
    await first.log.close()

    async def start(counted: int | None) -> dict[str, int]:
        document["budgets"] = {
            "each": [budget(0, used=BILLION)],
            "counted_instance": first.log.instance if counted is not None else None,
            "counted_number": counted or 0,
        }
        runtime = Runtime()
        runtime.apply(Bundle(settings=Settings.model_validate(document)))
        await runtime.log.open(Journal(tmp_path, runtime.log.instance))
        runtime.recover()
        await runtime.log.close()
        await runtime.close()
        return runtime.tally.used(NOW)

    assert await start(None) == {"budget": 5 * BILLION}
    assert await start(1) == {"budget": 3 * BILLION}
    assert await start(2) == {"budget": BILLION}
    await first.close()


@pytest.mark.anyio
async def test_the_gateway_goes_on_with_the_budgets_that_it_has(gateway: Gateway) -> None:
    use(gateway, 25 * 10**6)
    assert (await gateway.ask(max_tokens=1)).status_code == 200
    gateway.change(budgets=None)
    assert (await gateway.ask(max_tokens=1)).status_code == 429
    gateway.change(budgets={"each": []})
    assert (await gateway.ask(max_tokens=1)).status_code == 200


@pytest.mark.anyio
async def test_a_gateway_that_never_got_any_budgets_refuses_what_costs_money(
    models: Models,
) -> None:
    _, address = await models.start()
    gateway = Gateway(address)
    gateway.document["targets"][0]["prices"] = [price(1)]
    gateway.change(budgets=None)
    running = asyncio.create_task(gateway.listener.run())
    await until(lambda: gateway.listener.status.state == "running")
    answer = await gateway.ask()
    assert answer.status_code == 403
    assert "cost ledger cannot be read" in answer.json()["error"]["message"]
    gateway.change_target(is_free=True)
    assert (await gateway.ask()).status_code == 200
    await gateway.http.aclose()
    await gateway.openai.close()
    running.cancel()
    await gateway.listener.close(drain_seconds=0)
    await gateway.runtime.close()
