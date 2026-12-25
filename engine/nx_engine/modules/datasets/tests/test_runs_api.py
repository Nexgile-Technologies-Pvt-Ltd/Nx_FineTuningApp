"""The routes for work with a model."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.curation import Curation
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.llm import GenerateRequest, Llm
from nx_engine.core import registry
from nx_engine.fakes.catalogue import LOCKED_TEACHER_ID, OPEN_TEACHER_ID, FakeCatalogue
from nx_engine.fakes.curation import FakeCuration, make_chunk
from nx_engine.fakes.llm import FakeLlm
from nx_engine.modules.datasets.service import DatasetsService
from nx_engine.modules.datasets.tests.samples import LINE, PROJECT, pairs_json

BASE = "/api/v1/datasets"


@pytest.fixture
def service(client: TestClient) -> Iterator[DatasetsService]:
    registry.current().provide(
        Curation,
        FakeCuration(
            [
                make_chunk(
                    f"Sample rule {i}.",
                    project_id=PROJECT,
                    document_id=f"doc-{i // 2}",
                    heading_path=("Rules", "Limits"),
                    category_id="claims" if i < 8 else None,
                    category_name="Claims" if i < 8 else None,
                )
                for i in range(12)
            ]
        ),
    )
    found = registry.get(Datasets)
    assert isinstance(found, DatasetsService)
    yield found
    found.runs.stop()


@pytest.fixture
def llm(service: DatasetsService) -> FakeLlm:
    catalogue = FakeCatalogue()
    found = FakeLlm(catalogue, answer=lambda _: pairs_json(("What is it?", "A sample rule.")))
    registry.current().provide(Catalogue, catalogue)
    registry.current().provide(Llm, found)
    return found


@pytest.fixture
def draft(client: TestClient) -> str:
    body = {"project_id": PROJECT, "line_id": LINE, "name": "Claims"}
    return str(client.post(f"{BASE}/versions", json=body).json()["id"])


def ask(client: TestClient, method: str, path: str, status: int = 200, **body: Any) -> Any:
    answer = client.request(method, f"{BASE}{path}", json=body or None)
    assert answer.status_code == status, answer.text
    return answer.json()


def test_from_the_passages_to_the_rows(
    client: TestClient, service: DatasetsService, llm: FakeLlm, draft: str
) -> None:
    assert ask(client, "GET", f"/versions/{draft}/passages") == [
        {"category_id": "claims", "name": "Claims", "passages": 8, "without_rows": 8},
        {"category_id": None, "name": None, "passages": 4, "without_rows": 4},
    ]
    settings: dict[str, Any] = {
        "model_id": OPEN_TEACHER_ID,
        "category_ids": ["claims"],
        "per_passage": 1,
    }
    preview = ask(client, "POST", f"/versions/{draft}/pairs/preview", **settings)
    assert len(preview["passages"]) == 5
    first = preview["passages"][0]
    assert first["heading"] == "Rules › Limits"
    assert [m["role"] for m in first["pairs"][0]] == ["user", "assistant"]
    assert (preview["estimate"]["steps"], preview["estimate"]["rows"]) == (8, 8)
    assert ask(client, "GET", f"/versions/{draft}/runs") == []

    run = ask(client, "POST", f"/versions/{draft}/pairs", 201, **settings)
    service.runs.wait(run["id"])
    done = ask(client, "GET", f"/runs/{run['id']}")
    assert (done["state"], done["done"], done["total"], done["made"]) == ("succeeded", 8, 8, 8)
    assert done["seconds_left"] is None
    assert ask(client, "GET", f"/versions/{draft}/runs") == [done]
    assert ask(client, "GET", f"/runs/{run['id']}/failures") == []
    assert ask(client, "GET", f"/versions/{draft}/passages")[0]["without_rows"] == 0
    row = ask(client, "GET", f"/versions/{draft}/rows")["items"][0]
    assert (row["origin"], row["teacher"]) == ("teacher", OPEN_TEACHER_ID)


def test_a_locked_teacher_is_refused_with_the_next_step(
    client: TestClient, service: DatasetsService, llm: FakeLlm, draft: str
) -> None:
    for path in ("pairs", "pairs/preview"):
        problem = ask(client, "POST", f"/versions/{draft}/{path}", 403, model_id=LOCKED_TEACHER_ID)
        assert problem["code"] == "datasets.model_not_allowed"
        assert problem["next_step"]
    assert llm.calls == []


def test_pause_go_on_and_cancel(
    client: TestClient, service: DatasetsService, llm: FakeLlm, draft: str
) -> None:
    entered, go = threading.Event(), threading.Event()

    def slow(_: GenerateRequest) -> str:
        entered.set()
        go.wait(10)
        return pairs_json(("What is the rule?", "A sample rule."))

    llm.answer = slow
    run = ask(client, "POST", f"/versions/{draft}/pairs", 201, model_id=OPEN_TEACHER_ID)
    assert entered.wait(10)
    threading.Timer(0.05, go.set).start()
    paused = ask(client, "POST", f"/runs/{run['id']}/pause")
    assert paused["state"] == "paused"
    assert paused["done"] < 12
    ask(client, "POST", f"/runs/{run['id']}/resume")
    service.runs.wait(run["id"])
    assert ask(client, "GET", f"/runs/{run['id']}")["state"] == "succeeded"
    assert ask(client, "POST", f"/runs/{run['id']}/cancel")["state"] == "succeeded"


def test_wrong_settings_and_unknown_runs(
    client: TestClient, service: DatasetsService, llm: FakeLlm, draft: str
) -> None:
    ask(client, "POST", f"/versions/{draft}/pairs", 422, model_id=OPEN_TEACHER_ID, per_passage=11)
    ask(client, "POST", f"/versions/{draft}/pairs", 422, model_id=OPEN_TEACHER_ID, kinds=["poem"])
    missing = "00000000-0000-7000-8000-000000000000"
    assert ask(client, "GET", f"/runs/{missing}", 404)["code"] == "datasets.run_not_found"
