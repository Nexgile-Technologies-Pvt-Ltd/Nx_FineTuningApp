"""The routes, and one call through the real parts: security, ledger, price book and catalogue."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.cost import Cost
from nx_engine.contracts.llm import EgressRefusedError, Llm, ResultStatus
from nx_engine.contracts.security import Security
from nx_engine.core import registry
from nx_engine.core.api import create_app
from nx_engine.core.settings import Settings
from nx_engine.modules.llm.service import LlmService
from nx_engine.testing import BASE_URL

from .stand_in import StandIn, openai_says
from .support import OPEN, ask

CLAUDE = {"name": "Claude", "kind": "anthropic", "key": "sample-key-0001"}


def test_a_connection_from_start_to_end(client: TestClient) -> None:
    empty = client.get("/api/v1/llm/connections").json()
    assert empty["connections"] == []
    assert [kind["kind"] for kind in empty["kinds"]] == [
        "anthropic",
        "openai",
        "google",
        "xai",
        "compatible",
    ]
    added = client.post("/api/v1/llm/connections", json=CLAUDE)
    assert added.status_code == 201
    connection = added.json()
    assert connection["has_key"]
    assert not connection["address_allowed"]
    assert "sample-key" not in added.text
    place = f"/api/v1/llm/connections/{connection['id']}"
    changed = client.put(
        place, json={"name": "Claude", "kind": "anthropic", "allow_address": True}
    ).json()
    assert changed["address_allowed"]
    assert changed["has_key"]
    assert client.delete(place).status_code == 204
    assert client.get("/api/v1/llm/connections").json()["connections"] == []
    gone = client.post(f"{place}/check")
    assert gone.status_code == 404
    assert gone.json()["code"] == "llm.connection_not_found"


def test_a_server_by_the_hour_keeps_its_gpu(client: TestClient) -> None:
    server = {
        "name": "Sample server",
        "kind": "compatible",
        "base_url": "http://127.0.0.1:9/v1",
        "path": "own_gpu:sample-server",
        "gpu": "sample-gpu",
        "gpu_count": 2,
        "models": [{"model_id": OPEN, "service_name": "sample/open"}],
    }
    added = client.post("/api/v1/llm/connections", json=server)
    assert added.status_code == 201, added.text
    place = f"/api/v1/llm/connections/{added.json()['id']}"
    (shown,) = client.get("/api/v1/llm/connections").json()["connections"]
    assert (shown["path"], shown["gpu"], shown["gpu_count"]) == (server["path"], "sample-gpu", 2)
    by_token = server | {"path": "direct:sample", "gpu": None, "gpu_count": 1}
    changed = client.put(place, json=by_token).json()
    assert (changed["path"], changed["gpu"], changed["gpu_count"]) == ("direct:sample", None, 1)
    refused = client.put(place, json=server | {"gpu": None})
    assert refused.json()["code"] == "llm.connection_not_valid"


def test_a_wrong_connection_says_what_to_do(client: TestClient) -> None:
    refused = client.post("/api/v1/llm/connections", json=CLAUDE | {"key": None})
    assert refused.status_code == 422
    assert refused.json()["code"] == "llm.connection_not_valid"
    assert refused.json()["next_step"]


def test_a_key_that_is_too_long_does_not_come_back_in_the_error(client: TestClient) -> None:
    refused = client.post("/api/v1/llm/connections", json=CLAUDE | {"key": "secretkey" * 1000})
    assert refused.status_code == 422
    assert "secretkey" not in refused.text


def test_kept_answers(client: TestClient) -> None:
    assert client.get("/api/v1/llm/answers").json() == {"count": 0, "keep_days": 30}
    assert client.delete("/api/v1/llm/answers").json()["count"] == 0


# --- through the real parts ----------------------------------------------------


@pytest.fixture
def real(settings: Settings) -> Iterator[TestClient]:
    parts = settings.enable_modules | {"catalogue", "cost", "pricing", "security"}
    app = create_app(replace(settings, enable_modules=parts))
    headers = {"Authorization": f"Bearer {settings.token}"}
    with TestClient(app, BASE_URL, headers=headers) as opened:
        yield opened


def test_one_call_through_the_real_parts(real: TestClient) -> None:
    llm, security = registry.get(Llm), registry.get(Security)
    assert isinstance(llm, LlmService)
    for part in (security, registry.get(Cost)):
        assert part.__class__.__module__.startswith("nx_engine.modules")
    with StandIn(openai_says("Hello there")) as server:
        body = {
            "name": "Sample service",
            "kind": "compatible",
            "base_url": server.url,
            "models": [{"model_id": OPEN, "service_name": "sample/open"}],
            "key": "sample-key-0001",
            "session_only": True,
        }
        connection = real.post("/api/v1/llm/connections", json=body).json()
        with pytest.raises(EgressRefusedError):
            llm.generate(ask(), Purpose.TEACHER)
        place = f"/api/v1/llm/connections/{connection['id']}"
        change = body | {"allow_address": True, "internal": True}
        assert real.put(place, json=change).json()["address_allowed"]
        said = [piece.text for piece in llm.stream(ask(), Purpose.TEACHER)]
        assert "".join(said) == "Hello there"
        assert len(said) > 2
        assert llm.generate(ask(), Purpose.TEACHER).from_cache
        assert len(server.requests) == 1
        assert llm.generate(ask(sample=1), Purpose.TEACHER).status is ResultStatus.COMPLETE
    actions = [entry.action for entry in security.audit.search().entries]
    assert actions.count("llm.call_started") == actions.count("llm.call_ended") == 2
    assert "llm.connection_changed" in actions
    assert "security.address_allowed" in actions
    entries = registry.get(Cost).entries().items
    assert [item.entry.item for item in entries] == [OPEN, OPEN]
