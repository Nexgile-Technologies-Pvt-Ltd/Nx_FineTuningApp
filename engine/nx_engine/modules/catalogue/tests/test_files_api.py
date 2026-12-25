"""The routes for model files, with real jobs in processes of their own. All models are made up."""

from __future__ import annotations

import ssl
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.core.settings import Settings

from .certificates import certificate_for
from .sample_hub import CONFIG, PICKLE, TEMPLATE, SampleHub, as_json, sample_model, write
from .support import CLAUDE, SMALL

API = "/api/v1/catalogue"
NAME = "sample-org/sample-model"


@pytest.fixture
def hub() -> Iterator[SampleHub]:
    hub = SampleHub()
    hub.publish(NAME, sample_model())
    yield hub
    hub.close()


def ok(answer: Any, status: int = 200) -> Any:
    assert answer.status_code == status, answer.text
    return answer.json() if answer.content else None


def add(client: TestClient, hub: SampleHub) -> str:
    body = {"name": "Sample server", "url": hub.url, "is_internal": True}
    address_id: str = ok(client.post(f"{API}/addresses", json=body), 201)["id"]
    return address_id


def ended(client: TestClient, load: dict[str, Any]) -> dict[str, Any]:
    """Wait for the job as the app itself sees it."""
    until = time.monotonic() + 40
    while True:
        job: dict[str, Any] = ok(client.get(f"/api/v1/core/jobs/{load['id']}"))
        if job["state"] in ("succeeded", "failed", "cancelled"):
            return job
        assert time.monotonic() < until, job
        time.sleep(0.05)


def test_a_model_is_imported_checked_and_removed(client: TestClient, hub: SampleHub) -> None:
    address_id = add(client, hub)
    source = {"repository": NAME, "address_id": address_id}
    look = ok(client.post(f"{API}/import/look", json=source))
    assert look["model_id"] == "sample-model"
    assert look["licence"]["name"] == "Apache-2.0"
    assert look["decision"]["allowed"] and not look["needs_approval"]
    assert look["size_bytes"] == sum(len(content) for content in sample_model().values())

    refused = client.post(f"{API}/import", json=source)
    assert refused.json()["code"] == "catalogue.request_not_valid"
    load = ok(client.post(f"{API}/import", json={**source, "revision": look["revision"]}), 202)
    assert load["is_import"]
    job = ended(client, load)
    assert job["state"] == "succeeded", job
    assert job["title"] == "Download sample-model"
    assert ok(client.get(f"{API}/loads")) == []

    files = ok(client.get(f"{API}/models/sample-model/files"))
    assert files["state"] == "here"
    assert files["gaps"] == files["unproven"] == []
    assert files["file_count"] == len(sample_model())
    row = next(
        row for row in ok(client.get(f"{API}/models"))["items"] if row["id"] == "sample-model"
    )
    assert (row["kind"], row["files"]) == ("imported", "here")

    newest = ok(client.post(f"{API}/models/sample-model/files/newest"))
    assert not newest["is_newer"]
    hub.publish(NAME, sample_model(chat_template__jinja=b"{{ messages }}"))
    newest = ok(client.post(f"{API}/models/sample-model/files/newest"))
    assert newest["is_newer"]
    assert newest["fixed_revision"] == look["revision"]

    load = ok(client.post(f"{API}/models/sample-model/files/check"), 202)
    assert ended(client, load)["state"] == "succeeded"
    assert ok(client.delete(f"{API}/models/sample-model/files")) == {"files_are_gone": True}
    assert ok(client.get(f"{API}/models/sample-model/files"))["state"] == "not_here"
    ok(client.delete(f"{API}/models/sample-model"), 204)
    assert client.get(f"{API}/models/sample-model").status_code == 404
    ok(client.delete(f"{API}/addresses/{address_id}"), 204)
    assert [item["id"] for item in ok(client.get(f"{API}/addresses"))] == ["hugging_face"]


def test_a_job_says_why_it_failed_and_can_go_on(client: TestClient, hub: SampleHub) -> None:
    source = {"repository": NAME, "address_id": add(client, hub)}
    commit = ok(client.post(f"{API}/import/look", json=source))["revision"]
    hub.instead["model.safetensors"] = sample_model()["model.safetensors"][:-1] + b"\1"
    load = ok(client.post(f"{API}/import", json={**source, "revision": commit}), 202)
    job = ended(client, load)
    assert job["state"] == "failed"
    assert "is not the file that the source describes" in job["reason"]
    assert "IT team" in job["next_step"]
    (waiting,) = ok(client.get(f"{API}/loads"))
    assert waiting["problem"]["code"] == "catalogue.model_file_changed"

    hub.instead.clear()
    ok(client.post(f"{API}/loads/{load['id']}/continue"))
    assert ended(client, load)["state"] == "succeeded"


def test_pause_and_cancel_a_real_job(client: TestClient, hub: SampleHub) -> None:
    source = {"repository": NAME, "address_id": add(client, hub)}
    commit = ok(client.post(f"{API}/import/look", json=source))["revision"]
    hub.break_at["model.safetensors"] = [100] * 6  # it waits between the tries
    load = ok(client.post(f"{API}/import", json={**source, "revision": commit}), 202)
    until = time.monotonic() + 30
    while not hub.asked_for("model.safetensors"):
        assert time.monotonic() < until
        time.sleep(0.02)
    ok(client.post(f"{API}/loads/{load['id']}/pause"))
    while ok(client.get(f"{API}/loads"))[0]["state"] != "paused":
        assert time.monotonic() < until
        time.sleep(0.05)
    paused = ok(client.get(f"{API}/loads"))[0]
    assert 0 < paused["done_bytes"] < paused["total_bytes"]
    assert ok(client.post(f"{API}/loads/{load['id']}/cancel"))["state"] == "cancelled"
    assert ok(client.get(f"{API}/loads")) == []
    assert client.get(f"{API}/models/sample-model").status_code == 404


def test_unsafe_and_unclear_requests(client: TestClient, hub: SampleHub, tmp_path: Path) -> None:
    pickle = write(
        tmp_path / "pickle", {"pytorch_model.bin": PICKLE, "config.json": as_json(CONFIG)}
    )
    answer = client.post(f"{API}/import/look", json={"folder": str(pickle)})
    assert (answer.status_code, answer.json()["code"]) == (422, "catalogue.model_not_safe")
    assert client.post(f"{API}/import/look", json={}).status_code == 422
    both = {"folder": str(pickle), "repository": NAME}
    assert client.post(f"{API}/import/look", json=both).status_code == 422
    answer = client.post(f"{API}/import/look", json={"repository": NAME})
    assert answer.json()["code"] == "catalogue.address_not_allowed"
    answer = client.post(f"{API}/import/look", json={"folder": "models/here"})
    assert "complete path" in answer.json()["detail"]
    bad = {"name": "Bad", "url": "ftp://example.com"}
    assert client.post(f"{API}/addresses", json=bad).status_code == 422
    assert client.delete(f"{API}/addresses/hugging_face").status_code == 422
    assert client.post(f"{API}/models/{CLAUDE}/files/load", json={}).status_code == 422
    assert client.post(f"{API}/models/{SMALL}/files/load", json={}).status_code == 403


def test_a_model_from_a_folder_gets_its_template(client: TestClient, tmp_path: Path) -> None:
    folder = write(tmp_path / "Mein Modell ü", sample_model(chat_template__jinja=None))
    source = {"folder": str(folder), "name": "Sample from a folder"}
    look = ok(client.post(f"{API}/import/look", json=source))
    assert (look["gaps"], look["revision"]) == (["chat_template"], None)
    load = ok(client.post(f"{API}/import", json=source), 202)
    assert ended(client, load)["state"] == "succeeded"
    url = f"{API}/models/sample-from-a-folder/files"
    assert ok(client.get(url))["gaps"] == ["chat_template"]
    template = write(tmp_path / "extra", {"mine.jinja": TEMPLATE.encode()}) / "mine.jinja"
    assert ok(client.post(f"{url}/add", json={"path": str(template)})) == {"gaps": []}
    assert ok(client.get(url))["added"] == ["chat_template.jinja"]


def test_a_token_is_kept_and_never_shown(client: TestClient, hub: SampleHub) -> None:
    address_id = add(client, hub)
    answer = client.put(f"{API}/addresses/{address_id}/token", json={"token": SampleHub.TOKEN})
    assert ok(answer)["has_token"]
    assert SampleHub.TOKEN not in answer.text + client.get(f"{API}/addresses").text
    assert not ok(client.put(f"{API}/addresses/{address_id}/token", json={"token": None}))[
        "has_token"
    ]


class TestWithRealSecurity:
    """The company's own certificate is set under Security, and every way out of the app uses it."""

    @pytest.fixture
    def settings(self, settings: Settings) -> Settings:
        return replace(settings, enable_modules=settings.enable_modules | {"security"})

    def test_a_private_server_with_its_own_certificate(
        self, client: TestClient, tmp_path: Path
    ) -> None:
        chain, key, company = certificate_for(tmp_path, "127.0.0.1")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(chain, key)
        hub = SampleHub(certificate=context)
        try:
            hub.publish(NAME, sample_model())
            source = {"repository": NAME, "address_id": add(client, hub)}
            refused = client.post(f"{API}/import/look", json=source)
            assert refused.status_code == 502
            assert "certificate" in refused.json()["detail"]
            assert not hub.requests

            body = {"certificate_file": str(company)}
            ok(client.patch("/api/v1/security/network-settings", json=body))
            commit = ok(client.post(f"{API}/import/look", json=source))["revision"]
            load = ok(client.post(f"{API}/import", json={**source, "revision": commit}), 202)
            job = ended(client, load)
            assert job["state"] == "succeeded", job
        finally:
            hub.close()
