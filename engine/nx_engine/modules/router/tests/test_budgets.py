"""Budgets of the ledger that cover the requests of agents."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.cost import (
    Activity,
    Budget,
    BudgetPeriod,
    BudgetScope,
    CostScope,
    Spending,
    WhenReached,
)
from nx_engine.contracts.pricing import Money
from nx_engine.contracts.router import RouteRequest
from nx_engine.contracts.security import EgressPurpose, Security
from nx_engine.core import registry
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID
from nx_engine.fakes.pricing import SAMPLE_OPEN, SAMPLE_TOKEN_PRICES
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.modules.router.agents import AgentValues
from nx_engine.modules.router.targets import LINE

from .support import World, until
from .test_gateway_process import ModelServer, ask, models, running

__all__ = ["models"]

NOW = datetime(2027, 1, 15, 12, tzinfo=UTC)
DIRECT = "direct:sample-provider"


def budget(scope: BudgetScope, scope_id: str, micros: int, **values: Any) -> Budget:
    fields: dict[str, Any] = {"name": f"Sample: {scope}", "period": BudgetPeriod.TOTAL}
    fields |= values
    return Budget(scope=scope, scope_id=scope_id, limit=Money(micros, "USD"), **fields)


def add_priced_model(world: World, base_url: str = "https://models.example/v1") -> str:
    sample = next(p for p in SAMPLE_TOKEN_PRICES if p.model == SAMPLE_OPEN)
    world.pricing._token_prices = (replace(sample, model=OPEN_STUDENT_ID),)
    return world.add_model(base_url, price_path=DIRECT)


def test_the_gateway_gets_every_budget_that_covers_a_request(world: World) -> None:
    world.now = NOW
    agent_id = world.add_agent(f"{LINE}{CLAIMS_LINE_ID}")
    another = world.router.add_agent(CLAIMS_PROJECT_ID, AgentValues(name="Sample: Another")).id
    month = {"period": BudgetPeriod.MONTH}
    cheaper = {
        "when_reached": WhenReached.USE_CHEAPER_MODEL,
        "cheaper_model": "sample-small",
        "switch_at_percent": 80,
    }
    for one in (
        budget(BudgetScope.AGENT, agent_id, 1_000, **month),
        budget(BudgetScope.PROJECT, CLAIMS_PROJECT_ID, 2_000, **cheaper),
        budget(BudgetScope.LINE, CLAIMS_LINE_ID, 3_000, spending=Spending.INFERENCE),
        budget(BudgetScope.PROJECT, CLAIMS_PROJECT_ID, 4_000, spending=Spending.TRAINING),
        budget(BudgetScope.AGENT, "somebody else", 5_000),
    ):
        world.cost.set_budget(one)
    # Another part of the app holds money of the project for a run.
    world.cost.reserve(
        CostScope(activity=Activity.EVALUATION, project_id=CLAIMS_PROJECT_ID),
        Money(700, "USD"),
        key="run",
    )
    sheet = world.router.snapshot().bundle.settings.budgets
    assert sheet is not None
    found = {b.agent_id or b.project_id or b.line_id: b for b in sheet.each}
    assert found.keys() == {agent_id, CLAIMS_PROJECT_ID, CLAIMS_LINE_ID}
    assert another not in found
    assert (found[agent_id].month, found[agent_id].limit_picos) == ("2027-01", 1_000 * 10**6)
    project = found[CLAIMS_PROJECT_ID]
    assert (project.used_picos, project.month) == (700 * 10**6, None)
    assert (project.cheaper_model, project.switch_at_picos) == ("sample-small", 1_600 * 10**6)
    assert found[agent_id].switch_at_picos is None


def test_without_a_budget_the_settings_stay_the_same(world: World) -> None:
    world.add_agent(None)
    budgets = world.router.snapshot().bundle.settings.budgets
    assert budgets is not None
    assert (budgets.each, budgets.counted_instance) == ((), None)


def test_a_ledger_that_cannot_be_read(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.add_agent(None)

    def broken(*_: Any) -> Any:
        raise RuntimeError("sample")

    monkeypatch.setattr(world.cost, "budgets", broken)
    # The gateway goes on with the budgets that it has.
    assert world.router.snapshot().bundle.settings.budgets is None


def test_the_test_field_says_which_budget_is_used_up(world: World) -> None:
    agent_id = world.add_agent(add_priced_model(world))
    world.cost.set_budget(budget(BudgetScope.AGENT, agent_id, 100))
    decision = world.router.decide(RouteRequest(agent_id=agent_id, input_tokens=1_000))
    assert decision.target_id is None
    (candidate,) = decision.candidates
    assert candidate.reason_code == "router.budget_reached"
    assert "“Sample: agent”" in candidate.reason
    # What the policy itself says does not depend on what is left of a budget today.
    book = world.router.routing.without_moves().book
    assert book.settings.budgets is not None
    assert book.settings.budgets.each == ()


@pytest.fixture
def agent(
    world: World, gateway_port: int, models: tuple[ModelServer, ModelServer]
) -> Iterator[tuple[str, str]]:
    agent_id = world.add_agent(add_priced_model(world, models[0].base_url))
    _, key = world.router.add_key(agent_id)
    yield agent_id, key


def spent(world: World, agent_id: str) -> Money:
    ((_, state),) = world.cost.budgets(BudgetScope.AGENT, agent_id)
    return state.spent


def test_a_budget_stops_the_real_gateway(
    world: World, agent: tuple[str, str], models: tuple[ModelServer, ModelServer]
) -> None:
    agent_id, key = agent
    # The stand-in model reports 1,000 tokens in and 100 out. By the made-up price of $0.15 and
    # $0.60 for 1M tokens, each request costs 210 micro-dollars, and may cost 303 before that.
    world.cost.set_budget(budget(BudgetScope.AGENT, agent_id, 730))
    world.router.start()
    running(world)
    answers = [ask(world, agent_id, key) for _ in range(5)]
    assert [a.status_code for a in answers] == [200, 200, 200, 429, 429]
    assert answers[-1].json()["error"]["type"] == "insufficient_quota"
    assert len(models[0].asked) == 3
    until(lambda: spent(world, agent_id) == Money(630, "USD"))

    # The same number comes back from the ledger, and nothing counts twice.
    link = world.router._link
    assert link is not None
    until(lambda: world.router.ledger.counted()[1] == 5)
    link.push()
    assert ask(world, agent_id, key).status_code == 429
    world.cost.set_budget(budget(BudgetScope.AGENT, agent_id, 940), reason="Sample")
    until(lambda: ask(world, agent_id, key).status_code == 200, seconds=10)
    assert ask(world, agent_id, key).status_code == 429
    until(lambda: spent(world, agent_id) == Money(840, "USD"))


def test_a_budget_holds_while_the_engine_is_away(
    world: World, agent: tuple[str, str], models: tuple[ModelServer, ModelServer]
) -> None:
    agent_id, key = agent
    world.cost.set_budget(budget(BudgetScope.AGENT, agent_id, 730))
    world.router.start()
    before = running(world)
    assert ask(world, agent_id, key).status_code == 200
    link = world.router._link
    assert link is not None
    link.stop(stop_gateway=False)
    world.router._link = None
    assert [ask(world, agent_id, key).status_code for _ in range(3)] == [200, 200, 429]

    world.router._stopping.set()
    world.router = world.service()
    world.router.start()
    assert running(world) == before
    until(lambda: spent(world, agent_id) == Money(630, "USD"))
    assert ask(world, agent_id, key).status_code == 429
    assert len(models[0].asked) == 3


def test_a_budget_of_the_real_ledger(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    egress = registry.get(Security).egress
    monkeypatch.setattr(egress, "_look_up", lambda host, port: ["93.184.215.14"])
    egress.allow("models.example", 443, EgressPurpose.MODEL_CALL)
    price = {
        "item": "claude-haiku-5-5",
        "path": DIRECT,
        "currency": "USD",
        "starts_on": "2026-01-01",
        "read_on": "2026-01-01",
        "source_note": "Made up for a test",
        "rates": [{"input": "1", "output": "2"}],
    }
    assert client.post("/api/v1/pricing/prices", json=price).status_code == 201
    model = {
        "name": "Sample: A model",
        "kind": "frontier",
        "model_id": "claude-haiku-5-5",
        "base_url": "https://models.example/v1",
        "upstream_model": "sample-upstream",
        "price_path": DIRECT,
    }
    url = "/api/v1/router"
    model_id = client.post(f"{url}/targets", json=model).json()["target"]["id"]
    body = {"name": "Sample: Agent", "project_id": CLAIMS_PROJECT_ID, "model": model_id}
    agent_id = client.post(f"{url}/agents", json=body).json()["agent"]["id"]
    limit = {
        "name": "Sample: Agent",
        "scope": "agent",
        "scope_id": agent_id,
        "limit": "0.001",
        "currency": "USD",
        "period": "month",
        "when_reached": "stop",
        "switch_at_percent": 80,
    }
    saved = client.post("/api/v1/cost/budgets", json=limit)
    assert saved.status_code == 200, saved.text
    question = {"agent_id": agent_id, "input_tokens": 1_000}
    tried = client.post(f"{url}/policy/try", json=question)
    assert tried.status_code == 200, tried.text
    (candidate,) = tried.json()["candidates"]
    assert "Sample: Agent" in candidate["reason"]
    assert candidate["reason_code"] == "router.budget_reached"
