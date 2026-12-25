"""The token preview and the totals over the API (E11.12). Models and rows are made up."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import Compute, PackKind
from nx_engine.contracts.datasets import Datasets
from nx_engine.core import jobs, registry
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, OPEN_TEACHER_ID, FakeCatalogue
from nx_engine.fakes.compute import FakeCompute
from nx_engine.modules.datasets.service import DatasetsService
from nx_engine.modules.datasets.tests.samples import LINE, PROJECT
from nx_engine.modules.datasets.tests.small_models import FAMILIES

BASE = "/api/v1/datasets"
QUESTION, ANSWER = "Who pays for the hail damage?", "The insurer pays."


@pytest.fixture
def model(client: TestClient, tmp_path: Path) -> Path:
    """The files of a small model on this computer."""
    folder = FAMILIES["chatml"].write(tmp_path / "model")
    (folder / "model.safetensors").write_bytes(b"sample, no weights")
    catalogue = FakeCatalogue()
    catalogue.put_local_files(OPEN_STUDENT_ID, folder)
    registry.current().provide(Catalogue, catalogue)
    return folder


@pytest.fixture
def asked(client: TestClient, tmp_path: Path) -> Path:
    """The training pack, with a stand-in for its Python. The file counts its starts."""
    script, log = Path(__file__).with_name("mark_answers.py"), tmp_path / "asked.txt"
    command = [sys.executable, str(script), str(log)]
    registry.current().provide(Compute, FakeCompute(commands={"python": command}))
    return log


@pytest.fixture
def draft(client: TestClient) -> str:
    body = {"project_id": PROJECT, "line_id": LINE, "name": "Claims"}
    version = str(client.post(f"{BASE}/versions", json=body).json()["id"])
    write(client, version, (QUESTION, ANSWER))
    write(client, version, ("Who pays?", "The insurer."), ("For hail?", "Yes."))
    return version


def write(client: TestClient, version: str, *turns: tuple[str, str]) -> None:
    messages = [
        {"role": role, "content": text}
        for turn in turns
        for role, text in zip(("user", "assistant"), turn, strict=True)
    ]
    sent = client.post(f"{BASE}/versions/{version}/rows", json={"messages": messages})
    assert sent.status_code == 201, sent.text


def get(client: TestClient, path: str, status: int = 200, **query: Any) -> Any:
    answer = client.get(f"{BASE}{path}", params={"model_id": OPEN_STUDENT_ID} | query)
    assert answer.status_code == status, answer.text
    return answer.json()


def first_row(client: TestClient, version: str) -> str:
    return str(client.get(f"{BASE}/versions/{version}/rows").json()["items"][0]["row_id"])


def count(client: TestClient, version: str, **more: Any) -> Any:
    sent = client.post(
        f"{BASE}/versions/{version}/tokens", json={"model_id": OPEN_STUDENT_ID} | more
    )
    assert sent.status_code == 202, sent.text
    jobs.wait(sent.json()["job_id"], 60)
    return get(client, f"/versions/{version}/tokens", **more)


def test_a_row_token_by_token(client: TestClient, model: Path, asked: Path, draft: str) -> None:
    found = get(client, f"/versions/{draft}/rows/{first_row(client, draft)}/tokens")
    (side,) = found["sides"]
    (part,) = side["parts"]
    text = "".join(token["text"] for token in side["tokens"][part["start"] : part["end"]])
    assert text == f"{ANSWER}<|im_end|>"
    assert (side["count"], side["counted"]) == (len(side["tokens"]), part["end"] - part["start"])
    assert (found["fate"], found["max_length"], found["exact"]) == ("whole", 2048, True)
    assert found["added_by_template"] == "You are a sample assistant, made up for tests."
    assert found["findings"] == ["added_by_template"]


def test_a_long_row_comes_in_parts(client: TestClient, model: Path, draft: str) -> None:
    path = f"/versions/{draft}/rows/{first_row(client, draft)}/tokens"
    whole = get(client, path)["sides"][0]
    part = get(client, path, skip=3, limit=4)["sides"][0]
    assert part["tokens"] == whole["tokens"][3:7]
    assert (part["count"], part["parts"]) == (whole["count"], whole["parts"])


def test_the_training_pack_is_asked_once_for_each_template(
    client: TestClient, model: Path, asked: Path, draft: str
) -> None:
    path = f"/versions/{draft}/rows/{first_row(client, draft)}/tokens"
    assert get(client, path) == get(client, path)
    assert asked.read_text().split() == ["asked"]


def test_without_the_training_pack_the_preview_says_so(
    client: TestClient, model: Path, draft: str
) -> None:
    path = f"/versions/{draft}/rows/{first_row(client, draft)}/tokens"
    registry.current().provide(Compute, FakeCompute(packs={}))
    found = get(client, path)
    assert (found["exact"], found["why_not_exact"]) == (
        False,
        "The training pack is not installed here.",
    )
    assert found["sides"][0]["counted"] > 0
    # The worker for Apple Silicon does without the marks, so there it is the same.
    registry.current().provide(Compute, FakeCompute(packs={PackKind.TRAINER_MLX: model}))
    assert get(client, path)["exact"] is True


def test_a_pack_that_fails_is_not_an_error(client: TestClient, model: Path, draft: str) -> None:
    command = [sys.executable, "-c", "raise SystemExit(1)"]
    registry.current().provide(Compute, FakeCompute(commands={"python": command}))
    found = get(client, f"/versions/{draft}/rows/{first_row(client, draft)}/tokens")
    assert (found["exact"], found["why_not_exact"]) == (False, "The training pack gave no answer.")


def test_a_model_without_a_chat_template_asks_for_one(
    client: TestClient, model: Path, draft: str
) -> None:
    (model / "chat_template.jinja").unlink()
    refused = get(client, f"/versions/{draft}/rows/{first_row(client, draft)}/tokens", 409)
    assert refused["code"] == "datasets.no_chat_template"
    assert "chat template" in refused["next_step"]
    failed = count(client, draft)
    assert (failed["state"], failed["totals"]) == ("failed", [])
    assert "no chat template" in failed["detail"]
    assert "chat template" in failed["next_step"]


def test_a_model_that_is_not_on_this_computer(client: TestClient, model: Path, draft: str) -> None:
    path = f"/versions/{draft}/rows/{first_row(client, draft)}/tokens"
    assert get(client, path, 409, model_id=OPEN_TEACHER_ID)["next_step"]


def test_the_text_of_a_blind_case_is_not_shown(
    client: TestClient, model: Path, draft: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = first_row(client, draft)
    service = registry.get(Datasets)
    assert isinstance(service, DatasetsService)
    monkeypatch.setattr(service, "hidden_rows", lambda: frozenset({row}))
    refused = get(client, f"/versions/{draft}/rows/{row}/tokens", 409)
    assert refused["code"] == "datasets.row_hidden"


def test_the_totals_of_a_version(client: TestClient, model: Path, asked: Path, draft: str) -> None:
    before = get(client, f"/versions/{draft}/tokens")
    assert (before["job_id"], before["rows"], before["totals"]) == (None, 2, [])
    after = count(client, draft)
    (totals,) = after["totals"]
    assert (after["state"], after["percent"], after["is_current"]) == ("succeeded", 100, True)
    assert (totals["form"], totals["train_rows"] + totals["validation_rows"]) == ("conversation", 2)
    sides = [
        get(client, f"/versions/{draft}/rows/{row['row_id']}/tokens")["sides"][0]
        for row in client.get(f"{BASE}/versions/{draft}/rows").json()["items"]
    ]
    assert totals["total_tokens"] == sum(side["count"] for side in sides)
    assert totals["answer_tokens"] == sum(side["counted"] for side in sides)
    assert totals["longest_tokens"] == max(side["count"] for side in sides)


def test_nothing_is_counted_twice(client: TestClient, model: Path, draft: str) -> None:
    first = count(client, draft)
    assert count(client, draft)["job_id"] == first["job_id"]
    shorter = count(client, draft, max_length=20)
    assert shorter["job_id"] != first["job_id"]
    assert shorter["totals"][0]["dropped_rows"] == 2
    assert {problem["row_id"] for problem in shorter["totals"][0]["dropped"]} == {
        row["row_id"] for row in client.get(f"{BASE}/versions/{draft}/rows").json()["items"]
    }


def test_totals_of_an_older_state_are_marked(client: TestClient, model: Path, draft: str) -> None:
    first = count(client, draft)
    write(client, draft, ("A new question?", "A new answer."))
    old = get(client, f"/versions/{draft}/tokens")
    assert (old["job_id"], old["is_current"], old["rows"]) == (first["job_id"], False, 3)
    new = count(client, draft)
    assert (new["is_current"], new["totals"][0]["train_rows"]) == (True, 3)
