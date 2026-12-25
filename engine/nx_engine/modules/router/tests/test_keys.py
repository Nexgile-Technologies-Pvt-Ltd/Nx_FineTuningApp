"""Keys of agents: their limits, their end, and how one replaces another."""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.router import RouterNotFoundError
from nx_engine.fakes.projects import CLAIMS_PROJECT_ID
from nx_engine.modules.router.agents import AgentNotAllowedError, KeyValues

from .support import World, until
from .test_gateway_process import ModelServer, ask, models, running

__all__ = ["models"]

URL = "/api/v1/router"
NOW = datetime(2027, 1, 15, 12, tzinfo=UTC)
LIMITS = KeyValues(
    expires_at=NOW + timedelta(days=10), requests_per_minute=60, tokens_per_minute=10_000
)


def test_the_gateway_gets_the_limits(world: World) -> None:
    world.now = NOW
    info, _ = world.router.add_key(world.add_agent(None), LIMITS)
    (sent,) = world.router.snapshot().bundle.settings.keys
    assert (sent.requests_per_minute, sent.tokens_per_minute) == (60, 10_000)
    assert sent.expires_at == NOW + timedelta(days=10)

    changed = world.router.change_key(info.id, KeyValues(tokens_per_minute=5_000))
    (sent,) = world.router.snapshot().bundle.settings.keys
    assert (sent.requests_per_minute, sent.tokens_per_minute) == (None, 5_000)
    assert (sent.expires_at, changed.ending) == (None, info.ending)
    entry = world.security.audit.entries[-1]
    assert entry.action == "router.key_changed"
    assert entry.details["requests_per_minute_before"] == 60
    assert entry.details["requests_per_minute"] is None


def test_a_change_that_changes_nothing_is_not_recorded(world: World) -> None:
    world.now = NOW
    info, _ = world.router.add_key(world.add_agent(None), LIMITS)
    world.router.change_key(info.id, LIMITS)
    assert world.security.audit.entries[-1].action == "router.key_issued"


def test_old_and_new_work_together_for_a_set_time(world: World) -> None:
    world.now = NOW
    agent_id = world.add_agent(None)
    old, first = world.router.add_key(agent_id, LIMITS)
    new, second = world.router.replace_key(old.id, overlap=timedelta(hours=24))
    assert first != second
    assert (new.requests_per_minute, new.tokens_per_minute, new.expires_at) == (60, 10_000, None)
    sent = {k.id: k for k in world.router.snapshot().bundle.settings.keys}
    assert sent[old.id].expires_at == NOW + timedelta(hours=24)
    # Together they keep to the limits of one key.
    assert sent[new.id].counts_with == sent[old.id].counts_with == old.id

    third, _ = world.router.replace_key(new.id, overlap=timedelta(hours=1))
    assert third.replaces == old.id
    entry = world.security.audit.entries[-1]
    assert (entry.action, entry.object_id) == ("router.key_replaced", third.id)
    assert entry.details["old_key_ending"] == new.ending


def test_the_old_key_never_works_longer_than_before(world: World) -> None:
    world.now = NOW
    agent_id = world.add_agent(None)
    old, _ = world.router.add_key(agent_id, KeyValues(expires_at=NOW + timedelta(hours=2)))
    world.router.replace_key(old.id, overlap=timedelta(days=7))
    (info,) = [k for k in world.router.agents.keys(agent_id) if k.id == old.id]
    assert info.expires_at == NOW + timedelta(hours=2)


def test_a_key_that_ended_never_comes_back(world: World) -> None:
    world.now = NOW
    agent_id = world.add_agent(None)
    revoked, _ = world.router.add_key(agent_id)
    world.router.revoke_key(revoked.id)
    ended, _ = world.router.add_key(agent_id, KeyValues(expires_at=NOW + timedelta(minutes=1)))
    world.now += timedelta(minutes=1)
    for key_id in (revoked.id, ended.id):
        with pytest.raises(AgentNotAllowedError, match="does not work any more"):
            world.router.change_key(key_id, KeyValues())
        with pytest.raises(AgentNotAllowedError, match="does not work any more"):
            world.router.replace_key(key_id, overlap=timedelta(0))
    with pytest.raises(RouterNotFoundError):
        world.router.change_key("nope", KeyValues())


@pytest.mark.parametrize(
    "wrong",
    [
        KeyValues(requests_per_minute=0),
        KeyValues(tokens_per_minute=-1),
        KeyValues(expires_at=NOW),
        KeyValues(tasks=()),
    ],
)
def test_impossible_values_are_refused(world: World, wrong: KeyValues) -> None:
    world.now = NOW
    agent_id = world.add_agent(None)
    info, _ = world.router.add_key(agent_id)
    with pytest.raises(Exception, match=r"key|limit"):
        world.router.add_key(agent_id, wrong)
    with pytest.raises(Exception, match=r"key|limit"):
        world.router.change_key(info.id, wrong)
    with pytest.raises(AgentNotAllowedError):
        world.router.replace_key(info.id, overlap=timedelta(days=31))


def test_a_replaced_key_in_the_real_gateway(
    world: World, gateway_port: int, models: tuple[ModelServer, ModelServer]
) -> None:
    agent_id = world.add_agent(world.add_model(models[0].base_url))
    old, first = world.router.add_key(agent_id, KeyValues(requests_per_minute=3))
    world.router.start()
    running(world)
    assert ask(world, agent_id, first).status_code == 200
    _, second = world.router.replace_key(old.id, overlap=timedelta(seconds=2))
    assert ask(world, agent_id, first).status_code == 200
    assert ask(world, agent_id, second).status_code == 200
    # The fourth of three in this minute, whichever of the two keys it has.
    refused = ask(world, agent_id, second)
    assert refused.status_code == 429
    assert 1 <= int(refused.headers["retry-after"]) <= 60

    _, third = world.router.replace_key(
        next(k.id for k in world.router.agents.keys(agent_id) if k.id != old.id),
        overlap=timedelta(0),
    )
    assert ask(world, agent_id, second).status_code == 401
    assert ask(world, agent_id, third).status_code == 429


def test_no_key_is_anywhere_but_in_its_own_answer(
    world: World,
    gateway_port: int,
    models: tuple[ModelServer, ModelServer],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Search the database, the files and the log of the gateway, the log of the app and the
    activity log for every key."""
    caplog.set_level(logging.DEBUG)
    service_key = "sample-service-key-marker-4711"
    model_id = world.add_model(models[0].base_url)
    world.router.set_target_key(model_id, service_key)
    agent_id = world.add_agent(model_id)
    old, first = world.router.add_key(agent_id)
    ended, revoked = world.router.add_key(agent_id)
    _, second = world.router.replace_key(old.id, overlap=timedelta(hours=1))
    world.router.start()
    running(world)
    for key in (first, second, revoked):
        assert ask(world, agent_id, key).status_code == 200
    world.router.revoke_key(ended.id)
    # An agent goes on with the key that was revoked. After ten tries it gets slower.
    begin = time.monotonic()
    assert {ask(world, agent_id, revoked).status_code for _ in range(11)} == {401}
    assert time.monotonic() - begin > 1

    def noticed() -> list[Any]:
        found = world.security.audit.entries
        return [e for e in found if e.action == "router.many_wrong_keys"]

    until(lambda: noticed())
    (entry,) = noticed()
    assert (entry.details["agent_id"], entry.details["tries"]) == (agent_id, 11)
    until(lambda: len(world.router.list_decisions().items) == 3)
    world.router.stop()

    found = {
        "the log of the app": caplog.text,
        "the activity log": repr(world.security.audit.entries),
        "the list of agents": repr(world.router.agents.keys(agent_id)),
        "the decision log": repr(world.router.list_decisions().items),
        "an object": repr(world.router.snapshot().bundle.settings),
    }
    for file in world.folder.rglob("*"):
        if file.is_file():
            found[file.name] = file.read_bytes().decode("utf-8", errors="replace")
    assert {"workspace.db", "settings.json"} <= found.keys()
    for place, text in found.items():
        for key in (first, second, revoked, service_key):
            assert key not in text, place
    # The search works: it finds what may be there. SQLite writes new rows beside its file first.
    database = [text for place, text in found.items() if place.startswith("workspace.db")]
    assert any(old.ending in text for text in database)


def test_the_routes_for_keys(client: TestClient) -> None:
    body: dict[str, Any] = {"name": "Sample: Claims agent", "project_id": CLAIMS_PROJECT_ID}
    agent_id = client.post(f"{URL}/agents", json=body).json()["agent"]["id"]
    limits = {"requests_per_minute": 60, "tokens_per_minute": 10_000}
    issued = client.post(f"{URL}/agents/{agent_id}/keys", json=limits).json()
    key_id = issued["info"]["id"]
    assert issued["info"]["tokens_per_minute"] == 10_000

    changed = client.put(f"{URL}/keys/{key_id}", json={"requests_per_minute": 5})
    assert changed.json()["requests_per_minute"] == 5
    assert changed.json()["tokens_per_minute"] is None
    replaced = client.post(f"{URL}/keys/{key_id}/replace", json={"overlap_hours": 2})
    assert replaced.status_code == 201, replaced.text
    assert replaced.json()["info"]["replaces"] == key_id
    # Each key is in one answer only.
    listed = client.get(f"{URL}/agents").text
    for key in (issued["key"], replaced.json()["key"]):
        assert key not in listed
        assert key not in changed.text
    assert client.get(f"{URL}/agents/{agent_id}/key-use").json() == []
    assert client.get(f"{URL}/agents/nobody/key-use").status_code == 404
    assert client.put(f"{URL}/keys/{key_id}", json={"requests_per_minute": 0}).status_code == 422
    too_long = client.post(f"{URL}/keys/{key_id}/replace", json={"overlap_hours": 721})
    assert too_long.status_code == 422
