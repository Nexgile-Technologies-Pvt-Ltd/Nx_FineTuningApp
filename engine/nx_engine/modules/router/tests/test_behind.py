"""An agent that is a gateway of the customer, and passes on requests of others."""

from __future__ import annotations

import time

import httpx
from fastapi.testclient import TestClient
from nx_gateway.behind import sign
from nx_gateway.settings import SpeaksFor

from nx_engine.contracts.router import Result
from nx_engine.fakes.projects import CLAIMS_PROJECT_ID
from nx_engine.modules.router.agents import AgentValues

from .support import World, until
from .test_gateway_process import ModelServer, models, running

__all__ = ["models"]

URL = "/api/v1/router"


def test_a_real_request_through_another_gateway(
    world: World, gateway_port: int, models: tuple[ModelServer, ModelServer]
) -> None:
    model = world.add_model(models[0].base_url)
    agent_id = world.add_agent(model)
    agent = world.router.get_agent(agent_id)
    values = AgentValues(name="Sample: LiteLLM", speaks_for=SpeaksFor.EVERY_AGENT)
    front = world.router.add_agent(agent.project_id, values)
    _, key = world.router.add_key(front.id)
    world.router.start()
    running(world)
    slug = agent.address.split("/")[-2]

    def ask(**headers: str) -> httpx.Response:
        return httpx.post(
            f"{front.address}/chat/completions",
            json={"model": "auto", "messages": [{"role": "user", "content": "Hello"}]},
            headers={"authorization": f"Bearer {key}", "x-nx-agent": slug} | headers,
            trust_env=False,
            timeout=20,
        )

    signature = {"x-nx-signature": sign(key, int(time.time()), slug), "idempotency-key": "1"}
    assert [ask(**signature).status_code for _ in range(2)] == [200, 200]
    assert ask().json()["error"]["code"] == "router.signature_missing"
    assert len(models[0].asked) == 1

    entries = until(lambda: _entries(world, 2))
    assert [(e.decision.agent_id, e.result) for e in entries] == [
        (front.id, Result.REFUSED),
        (agent_id, Result.ANSWERED),
    ]
    # Its key knows all of them, whichever agent they were for.
    (use,) = world.router.use_of_keys(front.id, days=1)
    assert (use.requests, use.refused) == (2, 1)
    assert world.router.use_of_keys(agent_id, days=1) == []


def _entries(world: World, count: int) -> list:  # type: ignore[type-arg]
    found = list(world.router.list_decisions().items)
    return found if len(found) == count else []


def test_the_setting_is_stored_and_logged(client: TestClient) -> None:
    body = {"name": "Sample: LiteLLM", "project_id": CLAIMS_PROJECT_ID, "speaks_for": "project"}
    made = client.post(f"{URL}/agents", json=body)
    assert made.status_code == 201, made.text
    assert made.json()["speaks_for"] == "project"
    agent_id = made.json()["agent"]["id"]
    changed = client.put(f"{URL}/agents/{agent_id}", json={"name": "Sample: LiteLLM"})
    assert changed.json()["speaks_for"] is None
    wrong = client.put(f"{URL}/agents/{agent_id}", json={"name": "Sample", "speaks_for": "x"})
    assert wrong.status_code == 422


def test_the_gateway_gets_the_setting(world: World) -> None:
    agent_id = world.add_agent(None, speaks_for=SpeaksFor.ITS_PROJECT)
    (agent,) = world.router.snapshot().bundle.settings.agents
    assert agent.speaks_for is SpeaksFor.ITS_PROJECT
    world.router.change_agent(agent_id, AgentValues(name=agent.name))
    entry = world.security.audit.entries[-1]
    assert entry.action == "router.agent_changed"
    assert (entry.details["speaks_for"], entry.details["speaks_for_before"]) == (None, "project")
