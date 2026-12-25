"""The cheaper options with the real `evaluation` module. Models and passages are stand-ins (#62)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.fit import Fit
from nx_engine.contracts.llm import Llm
from nx_engine.core import registry
from nx_engine.core.settings import Settings
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, OPEN_TEACHER_ID
from nx_engine.fakes.curation import FakeCuration, make_chunk
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.modules.fit.options.passages import PassageSearch
from nx_engine.modules.fit.service import FitService

WATER = "A branch may approve water damage up to 5,000 euros."
HIDDEN = "XYZZY"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """The stand-in for `llm` knows only the models of the stand-in for the catalogue."""
    return Settings(
        data_dir=tmp_path / "Nx Tést data",
        token="test-token",
        allow_fakes=True,
        enable_modules=frozenset({"evaluation", "fit"}),
        disable_modules=frozenset({"catalogue", "llm", "projects", "serving"}),
    )


def test_four_options_run_to_the_end_on_one_test_set(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    curation = FakeCuration([make_chunk(WATER, project_id=CLAIMS_PROJECT_ID)])
    comparisons = cast(FitService, registry.get(Fit)).comparisons
    monkeypatch.setattr(
        comparisons, "_search", lambda project_id: PassageSearch(project_id, curation)
    )
    llm = cast(FakeLlm, registry.get(Llm))
    # the made-up model knows the limit only when the passage is in front of it
    monkeypatch.setattr(
        llm, "answer", lambda request: "yes" if WATER in repr(request.messages) else "no"
    )
    cases = [
        {
            "question": f"May a branch approve water damage {n}?",
            "reference": "yes",
            "slice": "Water",
        }
        for n in range(3)
    ]
    blind = {"question": f"{HIDDEN} water?", "reference": "yes", "slice": "Water", "blind": True}
    made = client.post(
        "/api/v1/evaluation/test-sets",
        json={"line_id": CLAIMS_LINE_ID, "name": "Sample cases", "cases": [*cases, blind]},
    )
    assert made.status_code == 201, made.text
    better = client.post(
        "/api/v1/fit/prompts", json={"line_id": CLAIMS_LINE_ID, "text": "Answer yes or no."}
    ).json()

    started = client.post(
        "/api/v1/fit/options",
        json={
            "line_id": CLAIMS_LINE_ID,
            "test_set_id": made.json()["id"],
            "model_id": OPEN_TEACHER_ID,
            "improved_prompt_id": better["id"],
            "small_models": [OPEN_STUDENT_ID],
            "seen_cost": None,
        },
    )
    assert started.status_code == 202, started.text
    found = wait_for(client, started.json()["id"])

    assert found["test_set_version"] == 1
    passed = {one["option"]["kind"]: one["score"]["passed"] for one in found["results"]}
    assert passed == {"current_prompt": 0, "improved_prompt": 0, "small_model": 0, "retrieval": 3}
    assert {one["score"]["cases"] for one in found["results"]} == {3}
    assert HIDDEN not in repr(llm.calls)
    # three cases are too few for the rules (#151), so nobody says that it is good enough
    assert True not in {one["passes"] for one in found["results"]}
    said = f"{found['headline']} {found['detail']}"
    assert "with retrieval" in said and "with 3 of 3 cases" in said


def wait_for(client: TestClient, comparison_id: str) -> dict[str, Any]:
    for _ in range(400):
        found: dict[str, Any] = client.get(f"/api/v1/fit/options/{comparison_id}").json()
        if not found["running"]:
            return found
        time.sleep(0.02)
    raise AssertionError("The comparison did not end.")
