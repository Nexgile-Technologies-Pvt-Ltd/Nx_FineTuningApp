"""The app without any stand-in for another module: what a person gets who installs it.
Parts that are not finished are then missing, and the router has to work without them."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.security import EgressPurpose, Security
from nx_engine.core import registry
from nx_engine.core.settings import Settings
from nx_engine.modules.router.service import current

from .support import free_port, own_process_client, until
from .test_gateway_process import ANSWERED, ModelServer, models

__all__ = ["models"]
URL = "/api/v1/router"
#: What the screens load.
PLACES = (
    *("agents", "confidence", "gateway", "hard-cases", "log", "log/state", "own-gpus"),
    *("policy", "policy/versions", "prices", "rollouts", "rollouts/choices", "targets"),
)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "Nx Tést data",
        token="test-token",
        allow_fakes=False,
        enable_modules=frozenset({"router"}),
        disable_modules=frozenset({"datasets", "evaluation", "serving"}),
    )


@pytest.fixture
def real_gateway() -> None:
    """The conftest looks for this name."""


def test_no_agent_no_gateway(client: TestClient, real_gateway: None) -> None:
    for place in PLACES:
        answer = client.get(f"{URL}/{place}")
        assert answer.status_code == 200, (place, answer.text)
    gateway = client.get(f"{URL}/gateway").json()
    assert (gateway["state"], gateway["reason"]) == (
        "stopped",
        "The gateway starts with your first agent.",
    )
    assert current()._link is None


def test_from_the_first_agent_to_an_answer(
    client: TestClient, real_gateway: None, models: tuple[ModelServer, ...]
) -> None:
    current().change_listen(free_port(), network_access=False)
    address = httpx.URL(models[0].base_url)
    assert address.port is not None
    egress = registry.get(Security).egress
    egress.allow(address.host, address.port, EgressPurpose.MODEL_CALL, internal=True)
    draft = {"name": "Sample: Claims", "business_unit": "Sample", "owner_name": "Sample"}
    project = client.post("/api/v1/projects", json=draft)
    assert project.status_code == 201, project.text

    def add(place: str, body: dict[str, Any]) -> dict[str, Any]:
        answer = client.post(f"{URL}/{place}", json=body)
        assert answer.status_code == 201, answer.text
        found: dict[str, Any] = answer.json()
        return found

    model = {"name": "Sample: A model", "kind": "open", "model_id": "granite-4.2-3b"}
    model |= {"base_url": models[0].base_url, "upstream_model": "sample", "region": "local"}
    target = add("targets", model)["target"]
    assert target["ready"], target["not_ready_reason"]
    assert current()._link is None
    body = {"name": "Sample: Agent", "project_id": project.json()["id"], "model": target["id"]}
    agent = add("agents", body)["agent"]
    key = add(f"agents/{agent['id']}/keys", {})["key"]
    until(lambda: client.get(f"{URL}/gateway").json()["state"] == "running")

    question = {"model": "auto", "messages": [{"role": "user", "content": "Sample?"}]}
    with own_process_client(EgressPurpose.LOCAL_PROCESS) as http:
        headers = {"authorization": f"Bearer {key}"}
        answer = http.post(f"{agent['address']}/chat/completions", json=question, headers=headers)
    assert answer.status_code == 200, answer.text
    assert ANSWERED in answer.json()["choices"][0]["message"]["content"]
    until(lambda: client.get(f"{URL}/log").json()["items"])
    for place in PLACES:
        shown = client.get(f"{URL}/{place}")
        assert shown.status_code == 200, (place, shown.text)
