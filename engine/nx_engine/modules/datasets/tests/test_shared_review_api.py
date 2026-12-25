"""The routes of the review by several experts. All people and texts are made up."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.security import Actor, ActorKind, Identity, Right
from nx_engine.core import registry
from nx_engine.fakes.security import FakeIdentity
from nx_engine.modules.datasets.tests.samples import LINE, PROJECT, chat

BASE = "/api/v1/datasets"
type Ask = Callable[..., Any]


@pytest.fixture
def people() -> FakeIdentity:
    identity = FakeIdentity()
    registry.current().provide(Identity, identity)
    for name in ("Ada", "Ben", "Dea"):
        identity.add(name, Right.REVIEW, email=f"{name.lower()}@example.com")
    return identity


@pytest.fixture
def ask(client: TestClient, people: FakeIdentity) -> Iterator[Ask]:
    def ask(who: str, method: str, path: str, body: object = None, status: int = 200) -> Any:
        actor = Actor(kind=ActorKind.USER, name=who, id=f"person-{who.lower()}")
        with people.acting_as(actor):
            answer = client.request(method, f"{BASE}{path}", json=body)
        assert answer.status_code == status, answer.text
        return answer.json() if answer.content else None

    yield ask


def plan(**said: object) -> dict[str, object]:
    return {
        "categories": [{"category": "Visa", "experts": ["person-ada", "person-ben"]}],
        "deciders": ["person-dea"],
    } | said


def test_the_whole_way_from_the_plan_to_the_decision(ask: Ask) -> None:
    empty = ask("Dea", "GET", f"/shared-review/plan?project_id={PROJECT}&line_id={LINE}")
    assert empty["plan"] is None
    assert empty["people"][0] == {"id": "person-ada", "name": "Ada", "email": "ada@example.com"}
    body = {"project_id": PROJECT, "line_id": LINE, "plan": plan(rows=5)}
    saved = ask("Dea", "PUT", "/shared-review/plan", body)
    assert (saved["version"], saved["created_by"]) == (1, "Dea")
    assert saved["plan"]["reviewers"] == 2 and saved["plan"]["minimum"] == 0.667

    datasets = registry.get(Datasets)
    version = datasets.create_draft(name="Sample", project_id=PROJECT, line_id=LINE).id
    datasets.add_rows(version, [chat(f"Question {i}?", category="Visa") for i in range(5)])
    at = f"/versions/{version}/shared-review"
    blockers = ask("Dea", "GET", f"/versions/{version}")["blockers"]
    assert "datasets.shared_review_not_started" in [it["code"] for it in blockers]
    assert ask("Dea", "POST", f"{at}/rounds", {}, 201) == {"rows": 5, "passed_over": 0}
    [work] = ask("Ada", "GET", f"/shared-review/mine?project_id={PROJECT}")
    assert (work["version_id"], work["open"], work["to_decide"]) == (version, 5, 0)

    row = ask("Ada", "GET", f"{at}/tasks")["tasks"][0]["row_id"]
    no = {"decision": "reject", "points": [1], "comment": "Wrong day.", "seconds": 9}
    ask("Ada", "PUT", f"{at}/rows/{row}/answer", no, 204)
    assert ask("Ada", "GET", f"{at}/tasks")["answered"] == 1

    # Ben can ask every route that he may, and finds no trace of what Ada said.
    for path in (at, f"{at}/tasks", f"{at}/rows/{row}", f"/versions/{version}/rows/{row}"):
        found = str(ask("Ben", "GET", path))
        assert "Wrong day." not in found and "reject'" not in found.replace("'rejected'", "")
    assert ask("Ben", "GET", f"{at}/rows/{row}")["answers"] == []

    ask("Ben", "PUT", f"{at}/rows/{row}/answer", {"decision": "accept", "seconds": 3}, 204)
    assert ask("Ben", "GET", f"{at}/rows/{row}", status=404)["code"] == "datasets.no_shared_task"
    shown = ask("Dea", "GET", f"{at}/rows/{row}")
    assert shown["task"]["decides"]
    assert {it["comment"] for it in shown["answers"]} == {"Wrong day.", ""}
    ask(
        "Dea",
        "PUT",
        f"{at}/rows/{row}/decision",
        {
            "decision": "edit",
            "comment": "The right day.",
            "seconds": 20,
            "messages": [
                {"role": "user", "content": "Question?"},
                {"role": "assistant", "content": "Twelve days."},
            ],
        },
    )
    status = ask("Dea", "GET", at)
    [category] = status["categories"]
    assert (category["state"], category["waiting"], category["disputed"]) == ("waiting", 8, 0)
    assert category["agreement"]["rows"] == 1
    assert [it["name"] for it in status["experts"]] == ["Ada", "Ben"]
    assert status["unclear"][0]["point"] == 1


def test_an_edit_is_not_an_answer(ask: Ask) -> None:
    datasets = registry.get(Datasets)
    version = datasets.create_draft(name="Sample", project_id=PROJECT).id
    datasets.add_rows(version, [chat(category="Visa")])
    [row] = datasets.iter_rows(version)
    said = {"decision": "edit", "comment": "x", "seconds": 1}
    ask("Ada", "PUT", f"/versions/{version}/shared-review/rows/{row.row_id}/answer", said, 422)


def test_the_desktop_app_says_that_a_team_server_is_needed(client: TestClient) -> None:
    said = {"project_id": PROJECT, "plan": plan()}
    refused = client.put(f"{BASE}/shared-review/plan", json=said)
    assert refused.status_code == 422
    assert "team server" in refused.json()["next_step"]
    assert client.get(f"{BASE}/shared-review/mine?project_id={PROJECT}").json() == []
