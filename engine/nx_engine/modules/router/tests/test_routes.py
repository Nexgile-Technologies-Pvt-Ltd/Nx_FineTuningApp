"""The routes that the screens use."""

from __future__ import annotations

from fastapi.testclient import TestClient

from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID

URL = "/api/v1/router"
MODEL = {
    "name": "Sample: A model",
    "kind": "open",
    "model_id": "sample-open-student",
    "base_url": "https://models.example/v1",
    "upstream_model": "sample-upstream",
    "region": "eu",
    "api_key": "sample-service-key-marker",
}


def test_agents_models_and_keys(client: TestClient) -> None:
    assert client.get(f"{URL}/agents").json() == []
    added = client.post(f"{URL}/targets", json=MODEL)
    assert added.status_code == 201, added.text
    assert added.json()["has_key"]
    model_id = added.json()["target"]["id"]
    choices = client.get(f"{URL}/choices", params={"project_id": CLAIMS_PROJECT_ID}).json()
    assert {c["model"] for c in choices} >= {model_id, f"line:{CLAIMS_LINE_ID}"}

    body = {"name": "Sample: Claims agent", "project_id": CLAIMS_PROJECT_ID, "model": model_id}
    created = client.post(f"{URL}/agents", json=body)
    assert created.status_code == 201, created.text
    agent_id = created.json()["agent"]["id"]
    address = created.json()["agent"]["address"]
    issued = client.post(f"{URL}/agents/{agent_id}/keys", json={}).json()
    assert issued["key"].endswith(issued["info"]["ending"])

    changed = client.put(f"{URL}/agents/{agent_id}", json={"name": "New", "model": None}).json()
    assert (changed["agent"]["address"], changed["model"]) == (address, None)
    listed = client.get(f"{URL}/agents").text
    assert issued["key"] not in listed
    assert "sample-service-key-marker" not in client.get(f"{URL}/targets").text

    revoked = client.delete(f"{URL}/keys/{issued['info']['id']}").json()
    assert revoked["revoked_at"]
    assert client.delete(f"{URL}/agents/{agent_id}").status_code == 204
    assert client.delete(f"{URL}/targets/{model_id}").status_code == 204
    assert client.get(f"{URL}/targets").json() == []


def test_a_changed_model_keeps_its_key(client: TestClient) -> None:
    model_id = client.post(f"{URL}/targets", json=MODEL).json()["target"]["id"]
    without = {k: v for k, v in MODEL.items() if k != "api_key"} | {"name": "Sample: New name"}
    changed = client.put(f"{URL}/targets/{model_id}", json=without).json()
    assert (changed["target"]["name"], changed["has_key"]) == ("Sample: New name", True)


def test_the_gateway(client: TestClient) -> None:
    status = client.get(f"{URL}/gateway").json()
    assert (status["state"], status["network_access"]) == ("stopped", False)
    changed = client.put(f"{URL}/gateway", json={"port": 18_123, "network_access": True}).json()
    assert changed["address"] == "http://127.0.0.1:18123"
    assert changed["network_access"]
    assert client.put(f"{URL}/gateway", json={"port": 80, "network_access": False}).is_error


def test_errors_say_what_to_do(client: TestClient) -> None:
    answer = client.delete(f"{URL}/keys/nope")
    assert answer.status_code == 404
    assert answer.json()["code"] == "router.not_found"
    wrong = client.post(f"{URL}/targets", json=MODEL | {"base_url": "nowhere"})
    assert wrong.status_code == 403
    assert "https://" in wrong.json()["next_step"]
