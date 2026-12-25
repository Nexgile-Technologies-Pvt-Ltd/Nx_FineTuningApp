"""The routes, and the rule that no answer holds the text of a blind test case (EVL-2)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from nx_engine.contracts.datasets import Datasets, RowPurpose, TestCase
from nx_engine.contracts.evaluation import Evaluation
from nx_engine.core import registry
from nx_engine.core.settings import Settings
from nx_engine.fakes.evaluation import FakeEvaluation
from nx_engine.modules.datasets.service import DatasetsService
from nx_engine.modules.datasets.tests.samples import LINE, PROJECT, chat, passage

BASE = "/api/v1/datasets"
SECRET = "the secret word is heliotrope"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """The stand-in for test sets, also when the real `evaluation` is switched on."""
    return replace(settings, disable_modules=settings.disable_modules | {"evaluation"})


@pytest.fixture
def service(client: TestClient) -> DatasetsService:
    found = registry.get(Datasets)
    assert isinstance(found, DatasetsService)
    return found


def new_draft(client: TestClient, **more: Any) -> str:
    body = {"project_id": PROJECT, "line_id": LINE, "name": "Claims", **more}
    answer = client.post(f"{BASE}/versions", json=body)
    assert answer.status_code == 201, answer.text
    return str(answer.json()["id"])


def write(client: TestClient, version_id: str, question: str, answer: str, **more: Any) -> None:
    body = {
        "messages": [
            {"role": "user", "content": question},
            {"role": "assistant", "content": answer},
        ],
        **more,
    }
    sent = client.post(f"{BASE}/versions/{version_id}/rows", json=body)
    assert sent.status_code == 201, sent.text


def rows(client: TestClient, version_id: str, **filters: Any) -> list[dict[str, Any]]:
    answer = client.get(f"{BASE}/versions/{version_id}/rows", params=filters)
    assert answer.status_code == 200, answer.text
    return list(answer.json()["items"])


def test_from_a_new_dataset_to_a_frozen_version(client: TestClient) -> None:
    draft = new_draft(client)
    write(client, draft, "What does the policy pay for hail?", "It pays the repair.")
    write(client, draft, "Who files a claim?", "The policy holder.", category="Filing")

    (first, second) = rows(client, draft)
    assert first["messages"][1]["content"] == "It pays the repair."
    assert (second["category"], second["origin"], second["check"]) == (
        "Filing",
        "person",
        "not_checked",
    )
    details = client.get(f"{BASE}/versions/{draft}/rows/{first['row_id']}").json()
    assert details["written"].startswith("Written by ")

    edited = client.patch(
        f"{BASE}/versions/{draft}/rows/{first['row_id']}",
        json={
            "messages": [
                first["messages"][0],
                {"role": "assistant", "content": "It pays the repair, less the excess."},
            ]
        },
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["original"]["messages"][1]["content"] == "It pays the repair."

    frozen = client.post(f"{BASE}/versions/{draft}/freeze").json()
    assert frozen["already_there"] is False
    assert frozen["version"]["state"] == "frozen"
    assert len(frozen["version"]["digest"]) == 64
    listed = client.get(f"{BASE}/versions", params={"line_id": LINE}).json()["items"]
    assert [entry["id"] for entry in listed] == [draft]


def test_every_route_that_changes_something_refuses_a_frozen_version(client: TestClient) -> None:
    version = new_draft(client)
    write(client, version, "What does the policy pay for hail?", "It pays the repair.")
    row = rows(client, version)[0]["row_id"]
    assert client.post(f"{BASE}/versions/{version}/freeze").status_code == 200
    before = client.get(f"{BASE}/versions/{version}").json()["version"]

    message = {
        "messages": [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]
    }
    changes: dict[tuple[str, str], object] = {
        ("post", f"/versions/{version}/rows"): message,
        ("patch", f"/versions/{version}/rows/{row}"): message,
        ("post", f"/versions/{version}/rows/leave-out"): {"row_ids": [row]},
        ("post", f"/versions/{version}/rows/put-back"): {"row_ids": [row]},
        ("post", f"/versions/{version}/split"): {},
        ("post", f"/versions/{version}/freeze"): None,
        ("post", f"/versions/{version}/support"): {"model_id": None},
        ("post", f"/versions/{version}/imports"): {
            "digest": "0" * 64,
            "name": "rows.jsonl",
            "settings": {},
        },
        ("post", f"/versions/{version}/review/samples"): {},
        ("put", f"/versions/{version}/review/rows/{row}"): {"decision": "accept", "seconds": 1},
        ("put", f"/versions/{version}/review/samples/{row}/skipped/{row}"): None,
        ("post", f"/versions/{version}/files"): {"messages": []},
        ("post", f"/versions/{version}/pairs"): {"model_id": "sample-open-teacher"},
        ("post", f"/versions/{version}/pairs/preview"): {"model_id": "sample-open-teacher"},
        ("post", f"/versions/{version}/worse-answers"): {"model_id": "sample-open-teacher"},
        ("post", f"/versions/{version}/worse-answers/preview"): {"model_id": "sample-open-teacher"},
        ("post", f"/versions/{version}/edits-as-pairs"): {},
        ("put", f"/versions/{version}/mix"): {"goal": 3},
        ("post", f"/versions/{version}/made-up"): {"model_id": "sample-open-teacher"},
        ("post", f"/versions/{version}/made-up/preview"): {"model_id": "sample-open-teacher"},
        ("post", f"/versions/{version}/made-up/take-out"): {},
        ("put", f"/versions/{version}/made-up/in-test"): {"reason": "A sample reason."},
        ("post", f"/versions/{version}/unanswered"): {"model_id": "sample-open-teacher"},
        ("post", f"/versions/{version}/unanswered/preview"): {"model_id": "sample-open-teacher"},
        ("post", f"/versions/{version}/unanswered/look-again"): None,
        ("post", f"/versions/{version}/refusals"): {},
        ("post", f"/versions/{version}/copies/merge"): {},
        ("post", f"/versions/{version}/copies/unmerge"): {"names": ["a"]},
        ("post", f"/versions/{version}/copies/groups/a/decide"): {
            "answers": [{"answer": 1, "keep": True}, {"answer": 2, "keep": False}]
        },
        ("post", f"/versions/{version}/copies/dismiss"): {"names": ["a"]},
        ("post", f"/versions/{version}/copies/decisions/{row}/undo"): None,
        ("post", f"/versions/{version}/copies/compare"): {"model_id": "sample-open-teacher"},
        ("post", f"/versions/{version}/refusals/preview"): {},
        ("post", f"/versions/{version}/shared-review/rounds"): {},
        ("post", f"/versions/{version}/shared-review/permits"): {"category": "a", "reason": "b"},
        ("put", f"/versions/{version}/shared-review/rows/{row}/answer"): {
            "decision": "accept",
            "seconds": 1,
        },
        ("put", f"/versions/{version}/shared-review/rows/{row}/decision"): {
            "decision": "accept",
            "seconds": 1,
        },
    }
    for (method, path), body in changes.items():
        answer = client.request(method, BASE + path, json=body)
        assert (answer.status_code, answer.json()["code"]) == (409, "datasets.version_frozen"), path
        assert answer.json()["next_step"]
    assert client.get(f"{BASE}/versions/{version}").json()["version"] == before

    # A new route that writes to a version has to be added above, or to the ones that may.
    allowed = {
        f"/support/sample/{row}",
        "/overlaps/check",
        "/overlaps/keep",
        "/overlaps/reopen",
        # They change nothing in a frozen version.
        "/copies/check",
        "/copies/note",
        "/audience/overrides",
        "/exports",
        "/package",
        "/tokens",
        "",
    }
    start = f"{BASE}/versions/{{version_id}}"
    app = client.app
    assert isinstance(app, FastAPI)
    routes = {
        (
            method,
            path.removeprefix(start)
            .replace("{row_id}", row)
            .replace("{sample_id}", row)
            .replace("{ruling_id}", row)
            .replace("{name}", "a"),
        )
        for path, methods in app.openapi()["paths"].items()
        if path.startswith(start)
        for method in methods
        if method != "get"
    }
    assert ("delete", "") in routes
    known = {(method, path.removeprefix(f"/versions/{version}")) for method, path in changes}
    assert {(method, path) for method, path in routes if path not in allowed} == known


def test_the_same_content_points_to_the_version_that_is_there(client: TestClient) -> None:
    first, second = new_draft(client), new_draft(client, name="Again")
    for draft in (first, second):
        write(client, draft, "Who files a claim?", "The policy holder.")
    client.post(f"{BASE}/versions/{first}/freeze")
    again = client.post(f"{BASE}/versions/{second}/freeze").json()
    assert (again["already_there"], again["version"]["id"]) == (True, first)


def test_a_used_version_is_not_deleted_and_the_model_is_named(
    client: TestClient, service: DatasetsService
) -> None:
    version = new_draft(client)
    write(client, version, "Who files a claim?", "The policy holder.")
    client.post(f"{BASE}/versions/{version}/freeze")
    service.record_use(version, user_kind="model", user_id="m1", user_name="Claims triage 3")
    refused = client.delete(f"{BASE}/versions/{version}")
    assert refused.status_code == 409
    assert "Claims triage 3" in refused.json()["detail"]
    details = client.get(f"{BASE}/versions/{version}").json()
    assert [use["name"] for use in details["uses"]] == ["Claims triage 3"]

    other = new_draft(client)
    assert client.delete(f"{BASE}/versions/{other}").status_code == 204
    assert client.get(f"{BASE}/versions/{other}").status_code == 404


def test_rows_come_in_pages_and_can_be_filtered(
    client: TestClient, service: DatasetsService
) -> None:
    draft = new_draft(client)
    service.add_rows(
        draft,
        [
            chat(
                f"Question {i} about topic {i}?",
                f"Answer {i}.",
                purpose=RowPurpose.REFUSAL if i == 7 else RowPurpose.ANSWER,
            )
            for i in range(25)
        ],
    )
    seen: list[int] = []
    cursor = None
    while True:
        page = client.get(
            f"{BASE}/versions/{draft}/rows",
            params={"limit": 10} | ({} if cursor is None else {"cursor": cursor}),
        ).json()
        seen += [row["position"] for row in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == 25
    assert seen == sorted(set(seen))
    assert [r["messages"][0]["content"] for r in rows(client, draft, text="topic 24")] == [
        "Question 24 about topic 24?"
    ]
    assert [r["messages"][0]["content"] for r in rows(client, draft, purpose="refusal")] == [
        "Question 7 about topic 7?"
    ]
    bad = client.get(f"{BASE}/versions/{draft}/rows", params={"cursor": "x"})
    assert (bad.status_code, bad.json()["code"]) == (422, "core.bad_cursor")

    ids = [r["row_id"] for r in rows(client, draft)][:3]
    done = client.post(f"{BASE}/versions/{draft}/rows/leave-out", json={"row_ids": ids})
    assert done.json() == {"count": 3}
    assert len(rows(client, draft, left_out=True)) == 3
    assert client.get(f"{BASE}/versions/{draft}").json()["version"]["row_count"] == 22


def test_split_overlap_and_comparison(client: TestClient, service: DatasetsService) -> None:
    draft = new_draft(client)
    empty = client.post(f"{BASE}/versions/{draft}/split", json={})
    assert (empty.status_code, empty.json()["code"]) == (422, "datasets.split_not_possible")

    service.add_rows(
        draft,
        [
            chat(f"What is rule {i} of part {i}?", f"Rule {i}.", citations=(passage(f"d{i}", "p"),))
            for i in range(40)
        ],
    )
    preview = client.post(f"{BASE}/versions/{draft}/split", json={"seed": 7, "preview": True})
    assert preview.status_code == 200, preview.text
    assert client.get(f"{BASE}/versions/{draft}").json()["split"] is None
    done = client.post(f"{BASE}/versions/{draft}/split", json={"seed": 7}).json()
    assert done == preview.json()
    assert sum(done["rows"].values()) == 40
    details = client.get(f"{BASE}/versions/{draft}").json()
    assert details["split"]["seed"] == 7
    assert details["overlap"]["open"] == 0
    assert [b["code"] for b in details["blockers"]] == ["datasets.not_checked"]
    wrong = {"shares": {"train": 50, "validation": 10, "test": 10}}
    assert client.post(f"{BASE}/versions/{draft}/split", json=wrong).status_code == 422

    # A copy of a test question goes to the test side by itself.
    asked, said = rows(client, draft, split="test")[0]["messages"]
    write(client, draft, asked["content"], said["content"])
    assert rows(client, draft)[-1]["split"] == "test"

    # A test set that asks what the training data already says stops the freezing.
    learned = rows(client, draft, split="train")[0]["messages"][0]["content"]
    service.check_overlap(LINE, [TestCase(case_id="c1", question=learned)], test_set_id="t1")
    assert client.get(f"{BASE}/versions/{draft}").json()["overlap"]["out_of_date"] is True
    status = client.post(f"{BASE}/versions/{draft}/overlaps/check").json()
    assert (status["found"], status["open"], status["cases_checked"]) == (1, 1, 1)
    (overlap,) = client.get(f"{BASE}/versions/{draft}/overlaps").json()["items"]
    assert (overlap["cause"], overlap["case_id"], overlap["test_row"]) == ("same_text", "c1", None)
    refused = client.post(f"{BASE}/versions/{draft}/freeze")
    assert (refused.status_code, refused.json()["code"]) == (409, "datasets.version_not_ready")
    silent = client.post(f"{BASE}/versions/{draft}/overlaps/keep", json={"reason": " "})
    assert silent.status_code == 422
    kept = client.post(
        f"{BASE}/versions/{draft}/overlaps/keep", json={"reason": "A smoke test.", "numbers": [1]}
    )
    assert kept.json() == {"count": 1}
    assert client.get(f"{BASE}/versions/{draft}/support").json()["waiting"] == 40
    service.runs.wait(client.post(f"{BASE}/versions/{draft}/support", json={}).json()["id"])
    details = client.get(f"{BASE}/versions/{draft}").json()
    assert (details["kept_overlap_reasons"], details["blockers"]) == (["A smoke test."], [])
    assert client.post(f"{BASE}/versions/{draft}/overlaps/reopen", json={}).json() == {"count": 1}
    client.post(f"{BASE}/versions/{draft}/overlaps/keep", json={"reason": "A smoke test."})
    assert client.post(f"{BASE}/versions/{draft}/freeze").status_code == 200

    second = new_draft(client, name=None, parent_version_id=draft)
    write(client, second, "A new question about hail?", "Yes.")
    comparison = client.post(
        f"{BASE}/comparisons", json={"old_version_id": draft, "new_version_id": second}
    ).json()
    assert (comparison["added"], comparison["removed"], comparison["changed"]) == (1, 0, 0)
    changes = client.get(
        f"{BASE}/comparisons/{comparison['id']}/rows", params={"change": "added"}
    ).json()["items"]
    assert changes[0]["old"] is None
    assert changes[0]["new"]["messages"][0]["content"] == "A new question about hail?"


def test_the_check_of_the_answers(client: TestClient, service: DatasetsService) -> None:
    draft = new_draft(client)
    service.add_rows(
        draft,
        [
            chat("How long do I have?", "You have 14 days.", citations=(passage("d1", "14 days"),)),
            chat("What does it pay?", "It pays 9,000 euros.", citations=(passage("d2", "Hail."),)),
            chat("Who wrote this?", "A person."),
        ],
    )
    version = f"{BASE}/versions/{draft}"
    status = client.get(f"{version}/support").json()
    assert (status["waiting"], status["without_passage"], status["results"]) == (2, 1, {})
    run = client.post(f"{version}/support", json={"model_id": None})
    assert (run.status_code, run.json()["kind"]) == (201, "support")
    service.runs.wait(run.json()["id"])
    again = client.post(f"{version}/support", json={"model_id": None})
    assert (again.status_code, again.json()["code"]) == (422, "datasets.nothing_to_check")

    status = client.get(f"{version}/support").json()
    assert (status["waiting"], status["rejected"]) == (0, 0)
    first = rows(client, draft)[0]["row_id"]
    support = client.get(f"{version}/rows/{first}").json()["support"]
    assert (support["result"], support["judge"], support["own_work"]) == ("unsure", None, False)
    assert support["reason"]
    assert client.get(version).json()["version"]["rows_by_check"]["unsure"] == 2

    sample = client.get(f"{version}/support/sample").json()
    assert {row["question"] for row in sample} == {"How long do I have?", "What does it pay?"}
    judged = f"{version}/support/sample/{sample[0]['row_id']}"
    assert client.put(judged, json={"supported": True}).status_code == 204
    assert len(client.get(f"{version}/support/sample").json()) == 1
    assert client.get(f"{version}/support").json()["accuracy"]["unsure"] == 1
    unknown = client.put(f"{version}/support/sample/{draft}", json={"supported": True})
    assert unknown.status_code == 404


def test_no_answer_holds_the_text_of_a_blind_case(
    client: TestClient, service: DatasetsService
) -> None:
    evaluation = registry.get(Evaluation)
    assert isinstance(evaluation, FakeEvaluation)
    draft = new_draft(client)
    write(client, draft, f"Blind: {SECRET}?", f"Yes, {SECRET}.", split="test")
    write(client, draft, "Who files a claim?", "The policy holder.")
    blind = next(r["row_id"] for r in rows(client, draft, split="test"))
    client.patch(
        f"{BASE}/versions/{draft}/rows/{blind}",
        json={
            "messages": [
                {"role": "user", "content": f"Blind: {SECRET}, again?"},
                {"role": "assistant", "content": f"Yes, {SECRET}."},
            ]
        },
    )
    old = new_draft(client, name=None, parent_version_id=draft)
    assert SECRET in client.get(f"{BASE}/versions/{draft}/rows").text

    evaluation.hidden_rows.add(blind)
    second = new_draft(client, name="Empty")
    write(client, second, "Something else?", "Yes.")
    comparison = client.post(
        f"{BASE}/comparisons", json={"old_version_id": second, "new_version_id": old}
    ).json()["id"]
    answers = [
        client.get(BASE + path)
        for path in (
            "/versions",
            f"/versions/{draft}",
            f"/versions/{draft}/rows",
            f"/versions/{draft}/rows?text=heliotrope",
            f"/versions/{draft}/rows/{blind}",
            f"/versions/{draft}/overlaps",
            f"/comparisons/{comparison}/rows?change=added",
        )
    ]
    for format_ in ("rows", "chat"):
        export = client.post(f"{BASE}/versions/{draft}/exports", json={"format": format_})
        assert export.json()["blind_rows_left_out"] == 1
        answers += [export]
        answers += [client.get(f"{BASE}/exports/{f['digest']}") for f in export.json()["files"]]
    for answer in answers:
        assert answer.status_code < 300, answer.text
        assert SECRET not in answer.text, answer.request.url

    hidden = next(r for r in rows(client, draft) if r["row_id"] == blind)
    assert (hidden["hidden"], hidden["messages"]) == (True, [])
    # Finding nothing must look the same as a word that is not there.
    assert rows(client, draft, text="heliotrope") == []
    refused = client.patch(f"{BASE}/versions/{draft}/rows/{blind}", json={"category": "x"})
    assert (refused.status_code, refused.json()["code"]) == (409, "datasets.row_hidden")
    # Training and the overlap check still work with the full text.
    assert any(SECRET in str(row.messages) for row in service.iter_rows(draft))

    evaluation.hidden_rows.discard(blind)
    assert SECRET in client.get(f"{BASE}/versions/{draft}/rows").text


def test_an_archived_line_is_read_only(client: TestClient) -> None:
    body = {
        "project_id": PROJECT,
        "line_id": "01900000-0000-7000-8000-000000000013",
        "name": "Late",
    }
    answer = client.post(f"{BASE}/versions", json=body)
    assert (answer.status_code, answer.json()["code"]) == (409, "projects.line_archived")
