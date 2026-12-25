"""The same as `test_line.py`, over the routes of the real `projects` module."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.core.settings import Settings

PROJECTS = "/api/v1/projects"
EVALUATION = "/api/v1/evaluation"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "Nx Tést data",
        token="test-token",
        allow_fakes=True,
        enable_modules=frozenset({"evaluation", "projects"}),
    )


def test_the_page_of_a_line_shows_its_evaluation_and_a_deletion_takes_it_along(
    client: TestClient,
) -> None:
    def post(path: str, **body: Any) -> dict[str, Any]:
        answer = client.post(path, json=body)
        assert answer.status_code < 300, answer.text
        return dict(answer.json())

    def evaluation() -> dict[str, Any]:
        found = client.get(f"{PROJECTS}/lines/{line['id']}/pipeline").json()
        return next(dict(it) for it in found["stages"] if it["stage"] == "evaluate")

    project = post(PROJECTS, name="Sample", business_unit="Sample", owner_name="Sample Owner")
    line = post(
        f"{PROJECTS}/{project['id']}/lines",
        name="Sample claims",
        task_description="Made up",
        owner_name="Sample Owner",
    )
    assert evaluation()["reason"] == "There is no test set yet."
    cases = [{"question": "Sample?", "reference": "Sample"}]
    post(f"{EVALUATION}/test-sets", line_id=line["id"], name="Sample cases", cases=cases)
    assert evaluation()["state"] == "waiting"

    loss = client.get(f"{PROJECTS}/lines/{line['id']}/loss").json()
    assert {"kind": "test sets", "count": 1} in [
        {key: it[key] for key in ("kind", "count")} for it in loss["deleted"]
    ]
    gone = client.delete(f"{PROJECTS}/lines/{line['id']}", params={"confirm_name": line["name"]})
    assert gone.status_code < 300, gone.text
    left = client.get(f"{EVALUATION}/test-sets", params={"line_id": line["id"]})
    assert left.json().get("items", []) == []
