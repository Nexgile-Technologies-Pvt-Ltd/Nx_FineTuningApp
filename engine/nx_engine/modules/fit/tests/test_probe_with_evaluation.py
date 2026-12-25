"""What a base model knows, judged by the real `evaluation` module. The model and all facts are made up (#67)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.datasets import Datasets, Message, NewRow, RowKind, RowOrigin
from nx_engine.contracts.llm import Llm
from nx_engine.core import registry
from nx_engine.core.settings import Settings
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID

KNOWN = {f"Sample: what is {n} plus {n}?": f"{n + n}.0" for n in (2, 3)}
NEW = {f"Sample: how many boats has harbour {n}?": f"{n}7" for n in (2, 3, 4)}
#: 4.0 and "It is 4." are the same number, but not the same text.
NUMBERS = {"id": "number", "kind": "numeric", "name": "Same number", "settings": {}}


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """The stand-in for `llm` knows only the models of the stand-in for the catalogue."""
    return Settings(
        data_dir=tmp_path / "Nx Tést data",
        token="test-token",
        allow_fakes=True,
        enable_modules=frozenset({"evaluation", "fit"}),
        disable_modules=frozenset({"catalogue", "datasets", "llm", "projects"}),
    )


def facts() -> str:
    datasets = cast(Any, registry.get(Datasets))
    draft = datasets.create_draft(
        project_id=CLAIMS_PROJECT_ID, name="Sample: Numbers", line_id=CLAIMS_LINE_ID
    )
    datasets.add_rows(
        draft.id,
        [
            NewRow(
                kind=RowKind.CHAT,
                messages=(
                    Message(role="user", content=question),
                    Message(role="assistant", content=answer),
                ),
                origin=RowOrigin.PERSON,
            )
            for question, answer in (KNOWN | NEW).items()
        ],
    )
    return str(datasets.freeze(draft.id).id)


def body(client: TestClient, grader: dict[str, Any]) -> dict[str, Any]:
    made = client.post(
        "/api/v1/evaluation/test-sets",
        json={
            "line_id": CLAIMS_LINE_ID,
            "name": f"Sample cases {grader['id']}",
            "cases": [{"question": "Sample: what is 1 plus 1?", "reference": "2"}],
            "graders": [grader],
        },
    )
    assert made.status_code == 201, made.text
    return {
        "line_id": CLAIMS_LINE_ID,
        "dataset_version_id": facts(),
        "model_id": OPEN_STUDENT_ID,
        "test_set_id": made.json()["id"],
        "seen_cost": None,
    }


def test_the_graders_of_the_test_set_decide_what_is_known(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = cast(FakeLlm, registry.get(Llm))
    sums = {question: str(int(float(answer))) for question, answer in KNOWN.items()}
    monkeypatch.setattr(
        llm, "answer", lambda request: sums.get(request.messages[-1].content, "Perhaps 1")
    )
    setup = client.get("/api/v1/fit/probes/setup", params={"line_id": CLAIMS_LINE_ID}).json()
    assert setup["can_grade"] is True

    started = client.post("/api/v1/fit/probes", json=body(client, NUMBERS))
    assert started.status_code == 202, started.text
    probe = f"/api/v1/fit/probes/{started.json()['id']}"
    for _ in range(200):
        if (found := client.get(probe).json())["state"] != "running":
            break
        time.sleep(0.05)
    assert (found["state"], found["asked"]) == ("finished", 5), found["problem"]
    rows = client.get(f"{probe}/rows", params={"limit": 100}).json()["items"]
    groups = {one["question"]: one["group"] for one in rows}
    assert groups == dict.fromkeys(KNOWN, "known") | dict.fromkeys(NEW, "unknown")


def test_a_grader_that_needs_a_person_is_refused_before_the_model_is_asked(
    client: TestClient,
) -> None:
    llm = cast(FakeLlm, registry.get(Llm))
    person = {"id": "person", "kind": "human", "name": "A person", "settings": {}}
    answer = client.post("/api/v1/fit/probes", json=body(client, person))
    assert (answer.status_code, answer.json()["code"]) == (409, "fit.graders_cannot_decide")
    assert "a person decides about each answer" in answer.text
    assert llm.calls == []
