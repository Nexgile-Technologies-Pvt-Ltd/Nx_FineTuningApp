"""The routes of `serving` and the real service, with stand-ins for the programs."""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import Compute, PackKind
from nx_engine.contracts.registry import Registry
from nx_engine.contracts.security import Security
from nx_engine.contracts.serving import ModelRef, Purpose, Serving
from nx_engine.core import registry
from nx_engine.fakes.catalogue import FakeCatalogue, make_model
from nx_engine.fakes.compute import FakeCompute
from nx_engine.fakes.registry import FakeRegistry
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.serving.service import ServingService

from .support import CONFIG, HERE, eventually, weights
from .test_conversion import local_model

API = "/api/v1/serving"
BASE = "made-up-base"


@pytest.fixture
def stand_ins(client: TestClient) -> Iterator[tuple[FakeCompute, FakeSecurity]]:
    """The other modules, also when they are enabled in this version of the app."""
    packs = {PackKind.MODEL_SERVER: Path("/sample/packs/model_server")}
    real, compute, security = registry.get(Compute), FakeCompute(packs=packs), FakeSecurity()
    registry.current().provide(Compute, compute)
    registry.current().provide(Security, security)
    registry.current().provide(Registry, FakeRegistry(samples=False))
    yield compute, security
    registry.current().provide(Compute, real)  # So that it can stop with the app.


@pytest.fixture
def ready(
    client: TestClient, stand_ins: tuple[FakeCompute, FakeSecurity], tmp_path: Path
) -> Iterator[TestClient]:
    """A workspace where the made-up base model can start."""
    compute, _ = stand_ins
    catalogue = FakeCatalogue([make_model(BASE)])
    registry.current().provide(Catalogue, catalogue)
    tools = [sys.executable, str(HERE / "stand_in_tools.py")]
    compute.commands = {
        "python": tools,
        "llama-server": [sys.executable, str(HERE / "stand_in_server.py")],
    }
    model = local_model(
        tmp_path / "base",
        model__safetensors=weights("the base"),
        config__json=json.dumps(CONFIG).encode(),
    )
    catalogue.put_local_files(BASE, model.folder)
    yield client
    for program in compute.programs.values():
        program.end()


def test_start_look_and_stop(
    ready: TestClient, stand_ins: tuple[FakeCompute, FakeSecurity]
) -> None:
    answer = ready.post(f"{API}/servers", json={"base_model_id": BASE})
    assert answer.status_code == 202, answer.text
    server = answer.json()
    assert (server["is_test"], server["state"]) == (True, "starting")
    path = f"{API}/servers/{server['id']}"
    eventually(lambda: ready.get(path).json()["state"] == "ready")
    listed = ready.get(f"{API}/servers").json()["items"]
    assert [s["id"] for s in listed] == [server["id"]]
    assert listed[0]["memory_bytes"] > 0
    assert ready.post(f"{path}/stop").json()["state"] == "stopped"
    assert ready.get(f"{API}/servers").json()["items"] == []
    assert stand_ins[1].audit.actions() == ["serving.model_started", "serving.model_stopped"]


def test_no_answer_holds_the_key_or_the_address(ready: TestClient) -> None:
    serving = registry.get(Serving)
    assert isinstance(serving, ServingService)
    endpoint = serving.start(ModelRef.base(BASE), Purpose.EVALUATION)
    text = ready.get(f"{API}/servers").text + ready.get(f"{API}/servers/{endpoint.id}").text
    assert endpoint.id in text
    assert endpoint.api_key not in text
    assert "127.0.0.1" not in text


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        ({}, 422, None),
        ({"base_model_id": BASE, "version_id": "v"}, 422, None),
        # A release goes through the model line and its gate, never through this route.
        ({"base_model_id": BASE, "purpose": "production"}, 422, None),
        ({"base_model_id": "nowhere"}, 403, "serving.licence_refused"),
        ({"version_id": "nowhere"}, 404, "serving.model_not_found"),
    ],
)
def test_what_cannot_start(
    ready: TestClient, body: dict[str, str], status: int, code: str | None
) -> None:
    answer = ready.post(f"{API}/servers", json=body)
    assert answer.status_code == status, answer.text
    assert answer.json()["next_step"]
    if code:
        assert answer.json()["code"] == code


def test_a_server_that_is_not_there(client: TestClient) -> None:
    unknown = "01900000-0000-7000-8000-000000000001"
    assert client.get(f"{API}/servers/{unknown}").status_code == 404
    answer = client.post(f"{API}/servers/{unknown}/stop")
    assert (answer.status_code, answer.json()["code"]) == (404, "serving.endpoint_not_found")


def test_without_the_add_on_pack_it_says_so(
    ready: TestClient, stand_ins: tuple[FakeCompute, FakeSecurity]
) -> None:
    stand_ins[0].installed.clear()
    server = ready.post(f"{API}/servers", json={"base_model_id": BASE}).json()
    path = f"{API}/servers/{server['id']}"
    eventually(lambda: ready.get(path).json()["state"] == "failed")
    failed = ready.get(path).json()
    assert "not installed" in failed["reason"]
    assert failed["next_step"]
