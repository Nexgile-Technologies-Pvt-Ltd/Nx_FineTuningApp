"""The routes of `compute`, against the real module in an empty workspace."""

from __future__ import annotations

import functools
import json

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.security import Security
from nx_engine.core import registry
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.compute import service
from nx_engine.modules.compute.probe import Probe
from nx_engine.modules.compute.tests import sample_systems as systems

API = "/api/v1/compute"


@pytest.fixture
def two_gpus(monkeypatch: pytest.MonkeyPatch) -> None:
    system = systems.two_gpus()
    monkeypatch.setattr(service, "Probe", functools.partial(Probe, system=lambda: system))


def test_the_check_of_this_computer(client: TestClient) -> None:
    first = client.get(f"{API}/probe").json()
    assert first["machine"]["memory_total_bytes"] > 0
    assert client.get(f"{API}/probe").json()["checked_at"] == first["checked_at"]
    again = client.post(f"{API}/probe")
    assert again.status_code == 200
    assert again.json()["checked_at"] > first["checked_at"]


def test_the_user_can_choose_another_gpu_and_it_is_kept(two_gpus: None, client: TestClient) -> None:
    report = client.get(f"{API}/probe").json()
    strong = report["chosen_gpu_id"]
    weak = next(gpu["id"] for gpu in report["machine"]["gpus"] if gpu["id"] != strong)
    chosen = client.put(f"{API}/probe/gpu", json={"gpu_id": weak}).json()
    assert (chosen["chosen_gpu_id"], chosen["chosen_by_user"]) == (weak, True)
    assert client.post(f"{API}/probe").json()["chosen_gpu_id"] == weak
    assert client.put(f"{API}/probe/gpu", json={"gpu_id": None}).json()["chosen_gpu_id"] == strong
    security = registry.get(Security)
    assert isinstance(security, FakeSecurity)
    assert security.audit.actions() == ["compute.gpu_chosen"] * 2


def test_a_gpu_that_is_not_there(two_gpus: None, client: TestClient) -> None:
    answer = client.put(f"{API}/probe/gpu", json={"gpu_id": "GPU-gone"})
    assert answer.status_code == 404
    assert answer.json()["code"] == "compute.gpu_not_found"
    assert answer.json()["next_step"]


def test_the_copy_for_support_holds_no_device_numbers(two_gpus: None, client: TestClient) -> None:
    report = client.get(f"{API}/probe").json()
    copy = client.get(f"{API}/probe/support-copy").json()
    assert copy["file_name"].endswith(".json")
    assert json.loads(copy["content"])["machine"]["memory_total_bytes"]
    for gpu in report["machine"]["gpus"]:
        assert gpu["id"] not in copy["content"]


def test_packs_are_listed(client: TestClient) -> None:
    items = client.get(f"{API}/packs").json()["items"]
    assert {item["kind"] for item in items} == {
        "trainer",
        "trainer_mlx",
        "model_server",
        "documents",
    }
    for item in items:
        assert item["state"] != "ready"
        assert (item["reason"] and item["next_step"]) or item["state"] == "not_installed"


def test_errors_of_packs_have_a_next_step(client: TestClient) -> None:
    for answer in (
        client.post(f"{API}/packs/trainer/versions/9.9.9/repair"),
        client.post(f"{API}/packs/trainer/install-from-file", json={"path": "/no/such.nxpack"}),
    ):
        assert answer.status_code >= 400
        assert answer.json()["code"].startswith("compute.")
        assert answer.json()["next_step"]
