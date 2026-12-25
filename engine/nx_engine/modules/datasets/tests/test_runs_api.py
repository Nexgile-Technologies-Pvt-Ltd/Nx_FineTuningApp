"""The routes for work with a model."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import Compute, PackKind
from nx_engine.contracts.curation import Curation
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.llm import GenerateRequest, Llm, ModelRoute, Place
from nx_engine.core import registry
from nx_engine.fakes.catalogue import LOCKED_TEACHER_ID, OPEN_TEACHER_ID, FakeCatalogue
from nx_engine.fakes.compute import FakeCompute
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


def test_the_user_reads_before_a_run_what_a_model_needs(
    client: TestClient, llm: FakeLlm, tmp_path: Path
) -> None:
    def place(model_id: str) -> Any:
        return ask(client, "GET", f"/model-place?model_id={quote(model_id, safe='')}")

    # Its files are missing, and so is the program that runs it. The user reads both at once.
    registry.current().provide(Compute, compute := FakeCompute(packs={}))
    both = place(OPEN_TEACHER_ID)
    assert both["needs"] == "files"
    assert "are not on this computer" in both["detail"]
    assert "“model_server” is not installed" in both["detail"]
    assert "download it" in both["next_step"]
    assert "Add-on packs" in both["next_step"]
    # Only the program is missing.
    (tmp_path / "model.safetensors").write_bytes(b"sample")
    assert isinstance(llm.catalogue, FakeCatalogue)
    llm.catalogue.put_local_files(OPEN_TEACHER_ID, tmp_path)
    assert place(OPEN_TEACHER_ID) == {
        "needs": "pack",
        "detail": "The add-on pack “model_server” is not installed.",
        "next_step": "Open Compute, choose Add-on packs and install it.",
    }
    compute.install_pack(PackKind.GPU_SERVER)
    assert place(OPEN_TEACHER_ID)["needs"] == "nothing"
    # Only the files are missing.
    registry.current().provide(Catalogue, FakeCatalogue())
    only_files = place(OPEN_TEACHER_ID)
    assert only_files["needs"] == "files"
    assert "not installed" not in only_files["detail"]
    # A provider answers, and then a server of the user on this computer.
    assert place(LOCKED_TEACHER_ID)["needs"] == "connection"
    here = ModelRoute(place=Place.CONNECTION, detail="The connection answers.", stays_here=True)
    llm.routes[LOCKED_TEACHER_ID] = here
    assert place(LOCKED_TEACHER_ID)["needs"] == "nothing"
    llm.routes[LOCKED_TEACHER_ID] = ModelRoute(
        place=Place.NOWHERE, detail="There is no connection.", next_step="Add one."
    )
    assert place(LOCKED_TEACHER_ID) == {
        "needs": "set_up", "detail": "There is no connection.", "next_step": "Add one.",
    }  # fmt: skip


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


def test_thin_categories_unanswered_questions_and_refusals(
    client: TestClient, service: DatasetsService, llm: FakeLlm, draft: str
) -> None:
    path = f"/versions/{draft}"
    mix = ask(client, "GET", f"{path}/mix")
    assert mix["plan"]["version"] == 1
    assert mix["plan"]["settings"]["most_made_up"] == 50
    assert [(c["name"], c["documents"], c["missing"]) for c in mix["categories"]] == [
        ("Claims", 4, 50),
        (None, 2, 0),
    ]
    settings = mix["plan"]["settings"] | {
        "goals": {"Claims": 4, "Travel": 5},
        "most_unanswered": 50,
        "most_refusals": 50,
        "refusals": [{"topic": "Taxes", "answer": "I cannot help.", "examples": ["My taxes?"]}],
    }
    assert ask(client, "PUT", f"{path}/mix", **settings)["version"] == 2
    states = {c["name"]: c["state"] for c in ask(client, "GET", f"{path}/mix")["categories"]}
    assert states == {"Claims": "short", "Travel": "no_documents", None: "enough"}

    numbers = iter(range(100))

    def teacher(request: GenerateRequest) -> str:
        assert request.context is not None
        said = {
            "made-up-1": {"pairs": [{"question": f"Case {next(numbers)}?", "answer": "A rule."}]},
            "unanswered-1": {"questions": [{"question": f"Gap {next(numbers)}?", "words": []}]},
            "refusals-2": {"messages": [{"message": f"Tax {next(numbers)}?"}]},
        }
        return json.dumps(said[request.context.prompt_version or ""])

    llm.answer = teacher
    body: dict[str, Any] = {"model_id": OPEN_TEACHER_ID}
    preview = ask(client, "POST", f"{path}/made-up/preview", **body)
    assert any("Travel" in warning for warning in preview["warnings"])
    run = ask(client, "POST", f"{path}/made-up", 201, **body)
    assert service.runs.wait(run["id"]).made == 4
    ask(client, "POST", f"{path}/unanswered/preview", count=2, **body)
    run = ask(client, "POST", f"{path}/unanswered", 201, count=2, **body)
    assert service.runs.wait(run["id"]).made == 1
    preview = ask(client, "POST", f"{path}/refusals/preview", per_topic=2, **body)
    assert (preview["examples"], preview["topics"][0]["answer"]) == (1, "I cannot help.")
    result = ask(client, "POST", f"{path}/refusals", 201, per_topic=2, **body)
    assert result["added"] == 1
    assert service.runs.wait(result["run"]["id"]).made == 1

    version = ask(client, "GET", path)["version"]
    assert version["rows_by_purpose"] == {"answer": 4, "not_in_documents": 1, "refusal": 2}
    run = ask(client, "POST", f"{path}/support", 201, model_id=None)
    service.runs.wait(run["id"])
    (question,) = (
        row
        for row in ask(client, "GET", f"{path}/rows")["items"]
        if row["purpose"] == "not_in_documents"
    )
    looked = ask(client, "GET", f"{path}/rows/{question['row_id']}")["support"]["looked"]
    assert (looked["passages"], looked["documents"]) == (12, 6)
    assert looked["closest"][0]["document_name"]
    assert ask(client, "POST", f"{path}/unanswered/look-again") == {"count": 0}

    assert ask(client, "POST", f"{path}/made-up/take-out", count=1) == {"count": 1}
    allowed = client.put(f"{BASE}{path}/made-up/in-test", json={"reason": "Only a try."})
    assert allowed.status_code == 204
    assert ask(client, "GET", f"{path}/mix")["allowed"]["reason"] == "Only a try."
