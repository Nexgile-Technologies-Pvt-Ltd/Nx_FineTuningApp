"""The routes for test cases that rest on changed documents, on a whole engine."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.evaluation import Evaluation
from nx_engine.core import registry as modules
from nx_engine.core.ids import new_id
from nx_engine.core.settings import Settings
from nx_engine.fakes.catalogue import OPEN_TEACHER_ID
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.fakes.projects import CLAIMS_LINE_ID

from .rules import POLICY, Rules
from .test_api_refresh import until

URL = "/api/v1/monitoring"
LINE = f"{URL}/lines/{CLAIMS_LINE_ID}/test-cases"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    more = {"training", "datasets", "curation", "sources", "llm", "catalogue"}
    return replace(settings, disable_modules=settings.disable_modules | more)


@pytest.fixture
def rules(client: TestClient, tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Rules:
    """The deadline of the travel policy changed, and one blind case rests on it too."""
    rules = Rules(tmp_path / "played.db")
    rules.add_case(
        "hidden", "How many days do I have?", "30 days.", [(POLICY, rules.chunks[0].text)]
    )
    rules.hide("hidden")
    rules.change("30 days", "45 days")
    evaluation: Any = modules.get(Evaluation)
    evaluation.sourced = rules.evaluation.sourced
    real = modules.get

    def get(contract: Any) -> Any:
        mine = {"Sources": rules.sources, "Curation": rules.world.library.curation}
        return mine.get(contract.__name__) or real(contract)

    monkeypatch.setattr(modules, "get", get)
    return rules


def test_from_a_changed_document_to_a_new_version_of_the_test_set(
    client: TestClient, rules: Rules
) -> None:
    watch = client.post(f"{LINE}/look").json()
    assert (watch["to_decide"], watch["blind_cases"], watch["problem"]) == (1, 1, None)
    assert client.get(f"{LINE}/watch").json()["to_decide"] == 1
    listed = client.get(LINE).json()
    assert listed["watch"]["to_decide"] == 1
    [found] = listed["items"]
    assert (found["kind"], found["rank"], found["state"]) == ("change", "answer", "open")
    assert found["draft"]["reference"] == "Within 45 days of the trip."
    assert "How many days do I have?" not in str(listed), "nobody learns about a blind case"

    one = f"{URL}/test-cases/{found['id']}"
    refused = client.post(f"{one}/decision", json={"decision": "take", "question": "Alone?"})
    assert (refused.status_code, refused.json()["code"]) == (
        422,
        "monitoring.case_decision_not_valid",
    )
    text = {"question": found["question"], "reference": "Within 45 days."}
    decided = client.post(f"{one}/decision", json={"decision": "take", **text}).json()
    assert (decided["state"], decided["decided_by"]) == ("accepted", "Local user")
    assert client.post(f"{one}/decide-again").json()["state"] == "open"
    client.post(f"{one}/decision", json={"decision": "take", **text})
    [made] = client.post(f"{LINE}/apply", json={}).json()
    assert (made["id"], made["version"]) == (CLAIMS_TEST_SET_ID, 3)
    assert client.get(LINE).json()["items"][0]["state"] == "applied"
    nothing = client.post(f"{LINE}/apply", json={})
    assert (nothing.status_code, nothing.json()["code"]) == (409, "monitoring.suggestion_not_open")


def test_a_model_writes_in_the_background(client: TestClient, rules: Rules) -> None:
    client.post(f"{LINE}/look")
    [found] = client.get(LINE).json()["items"]
    asked = client.post(
        f"{LINE}/drafts", json={"model_id": OPEN_TEACHER_ID, "suggestion_ids": [found["id"]]}
    )
    assert asked.status_code == 202, asked.text
    assert asked.json()[0]["writing_with"]
    until(lambda: client.get(LINE).json()["items"][0]["writing_with"] is None)
    now = client.get(LINE).json()["items"][0]
    assert now["draft_problem"] or now["draft"]["suggested_by"]


def test_an_approver_opens_the_blind_cases(client: TestClient, rules: Rules) -> None:
    client.post(f"{LINE}/look")
    assert client.post(f"{LINE}/open-blind", json={"reason": ""}).status_code == 422
    opened = client.post(f"{LINE}/open-blind", json={"reason": "The deadline changed."})
    assert opened.json() == {"count": 1}
    listed = client.get(LINE).json()
    assert (listed["watch"]["blind_cases"], len(listed["items"])) == (0, 2)


def test_what_is_not_there(client: TestClient) -> None:
    other = f"{URL}/lines/{new_id()}/test-cases"
    assert client.get(other).json()["code"] == "monitoring.line_not_found"
    lost = client.post(f"{URL}/test-cases/{new_id()}/decision", json={"decision": "decline"})
    assert (lost.status_code, lost.json()["code"]) == (404, "monitoring.suggestion_not_found")
