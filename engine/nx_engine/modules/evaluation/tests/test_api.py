"""The routes of `evaluation`. All texts are made up."""

from __future__ import annotations

import base64
import json
import logging
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.security import Audit
from nx_engine.core import db, registry
from nx_engine.fakes.datasets import CHAT_VERSION_ID
from nx_engine.fakes.projects import ARCHIVED_LINE_ID, CLAIMS_LINE_ID
from nx_engine.modules.evaluation.tests.helpers import MARKER

BASE = "/api/v1/evaluation"
OPEN = [
    {"question": f"Sample question {n}?", "reference": f"Sample answer {n}", "slice": "Motor"}
    for n in range(3)
]
BLIND = [
    {
        "question": f"{MARKER} hidden question {n}?",
        "reference": f"{MARKER} hidden answer {n}",
        "passages": [{"text": f"{MARKER} hidden passage {n}"}],
        "note": f"{MARKER} note",
        "slice": "Motor",
        "blind": True,
    }
    for n in range(2)
]


def make(client: TestClient, **changes: Any) -> dict[str, Any]:
    body = {"line_id": CLAIMS_LINE_ID, "name": "Sample cases", "cases": OPEN + BLIND} | changes
    answer = client.post(f"{BASE}/test-sets", json=body)
    assert answer.status_code == 201, answer.text
    made: dict[str, Any] = answer.json()
    return made


def as_file(name: str, text: str) -> dict[str, str]:
    return {"file_name": name, "content_base64": base64.b64encode(text.encode()).decode()}


def entries() -> str:
    return repr(registry.get(Audit).search(limit=200))


# --- The blind part -------------------------------------------------------


def test_blind_text_is_in_no_answer_of_any_route(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    """Calls every route that reads, and every route that changes, and searches the answers."""
    caplog.set_level(logging.DEBUG)
    made = make(client)
    hidden = _hidden_case_ids(made["id"])
    ids = {"test_set_id": made["id"], "case_id": hidden[0]}
    called = 0
    shown = ""
    paths = client.get("/api/v1/openapi.json").json()["paths"]
    for path, methods in paths.items():
        if not path.startswith(BASE) or "get" not in methods or "{run_id}" in path:
            continue
        for query in ({}, {"text": MARKER}, {"text": "hidden", "slice": "Motor"}):
            answer = client.get(path.format(**ids), params={"line_id": CLAIMS_LINE_ID, **query})
            shown += answer.text
            called += 1
    assert called >= 15
    change = {
        "base_version": 1,
        "reason": "Add the same question as an open case",
        "add": [{"question": BLIND[0]["question"]}],
    }
    refused = client.post(f"{BASE}/test-sets/{made['id']}/versions", json=change)
    assert refused.status_code == 422
    wrong = client.post(
        f"{BASE}/test-sets", json={"name": 5, "cases": [{"blind": "maybe", **BLIND[0]}]}
    )
    assert wrong.status_code == 422
    shown += refused.text + wrong.text
    assert MARKER not in shown
    assert MARKER not in entries()
    ours = [r.getMessage() for r in caplog.records if not r.name.startswith("httpx")]
    assert MARKER not in "\n".join(ours)  # The test client logs its own addresses.


def _hidden_case_ids(test_set_id: str) -> list[str]:
    with db.read_session() as session:
        rows = session.connection().exec_driver_sql(
            "SELECT id FROM evaluation_cases WHERE blind AND test_set_id = ?", (test_set_id,)
        )
        return [row[0] for row in rows]


def test_a_blind_case_is_refused_by_its_id(client: TestClient) -> None:
    made = make(client)
    answer = client.get(f"{BASE}/cases/{_hidden_case_ids(made['id'])[0]}")
    assert answer.status_code == 403
    assert answer.json()["code"] == "evaluation.case_hidden"


def test_opening_needs_a_reason_and_then_shows_the_cases(client: TestClient) -> None:
    made = make(client)
    address = f"{BASE}/test-sets/{made['id']}"
    assert made["blind_state"] == "blind"
    refused = client.post(f"{address}/open-blind", json={"version": 1, "reason": " "})
    assert refused.status_code == 422
    assert refused.json()["code"] == "evaluation.reason_needed"
    opened = client.post(f"{address}/open-blind", json={"version": 1, "reason": "Sample reason"})
    assert opened.json()["blind_state"] == "opened"
    page = client.get(f"{address}/cases").json()
    assert len(page["items"]) == 5
    assert page["hidden_blind_cases"] == 0
    uses = client.get(f"{address}/blind-uses").json()["items"]
    assert [(use["kind"], use["reason"]) for use in uses] == [("opened", "Sample reason")]


# --- Making and changing --------------------------------------------------


def test_a_change_makes_a_new_version_and_keeps_the_old_one(client: TestClient) -> None:
    made = make(client)
    address = f"{BASE}/test-sets/{made['id']}"
    first = client.get(f"{address}/cases").json()["items"][0]
    changed = client.post(
        f"{address}/versions",
        json={
            "base_version": 1,
            "reason": "The answer was wrong",
            "update": [
                {
                    "key": first["key"],
                    "case": {**OPEN[0], "reference": "A better sample answer"},
                    "was_wrong": True,
                }
            ],
        },
    )
    assert changed.status_code == 201
    assert changed.json()["version"] == 2
    versions = client.get(f"{address}/versions").json()["items"]
    assert [(v["test_set"]["version"], v["in_use"]) for v in versions] == [(2, True), (1, False)]
    assert versions[1]["corrected_cases"] == 1
    old = client.get(f"{address}/cases", params={"version": 1}).json()["items"][0]
    assert old["text"]["reference"] == "Sample answer 0"
    again = client.post(f"{address}/versions", json={"base_version": 1, "reason": "Late"})
    assert again.status_code == 409


def test_an_archived_line_is_read_only(client: TestClient) -> None:
    body = {"line_id": ARCHIVED_LINE_ID, "name": "Sample", "cases": OPEN}
    answer = client.post(f"{BASE}/test-sets", json=body)
    assert answer.status_code == 409
    assert answer.json()["code"] == "projects.line_archived"


def test_the_list_names_small_slices(client: TestClient) -> None:
    make(client)
    listed = client.get(f"{BASE}/test-sets", params={"line_id": CLAIMS_LINE_ID}).json()["items"]
    assert listed[0]["line_name"] == "Sample: Claims triage"
    slices = listed[0]["test_set"]["slices"]
    assert [(s["name"], s["cases"]) for s in slices] == [("Motor", 5)]
    assert "Only 5 cases" in slices[0]["warning"]
    assert len(client.get(f"{BASE}/test-sets").json()["items"]) == 1


# --- Files and datasets ---------------------------------------------------

CSV = """question,answer,category,critical
What is the sample limit?,1000,Motor,yes
Who is the sample contact?,The front desk,,no
,No question here,Motor,no
"""


def test_a_file_is_checked_before_it_is_imported(client: TestClient) -> None:
    file = as_file("cases.csv", CSV)
    check = client.post(f"{BASE}/test-sets/check-file", json=file).json()
    assert (check["cases"], check["critical"], check["without_category"]) == (2, 1, 1)
    assert check["problems"] == ["Line 4: the question is missing."]
    assert "contact" not in json.dumps(check)
    body = {"line_id": CLAIMS_LINE_ID, "name": "From a file", "file": file}
    refused = client.post(f"{BASE}/test-sets/from-file", json=body)
    assert refused.status_code == 422
    assert "Line 4" in refused.json()["detail"]
    made = client.post(f"{BASE}/test-sets/from-file", json={**body, "leave_out_problems": True})
    assert made.status_code == 201
    slices = {s["name"]: s["cases"] for s in made.json()["slices"]}
    assert slices == {"Motor": 1, "not assigned": 1}


def test_a_broken_transfer_is_refused(client: TestClient) -> None:
    broken = {"file_name": "a.csv", "content_base64": "&&&"}
    assert client.post(f"{BASE}/test-sets/check-file", json=broken).status_code == 422


def test_a_share_can_be_hidden_at_import(client: TestClient) -> None:
    lines = "\n".join(
        json.dumps({"question": f"Sample {n}?", "answer": str(n), "category": "Motor"})
        for n in range(40)
    )
    made = client.post(
        f"{BASE}/test-sets/from-file",
        json={
            "line_id": CLAIMS_LINE_ID,
            "name": "With a hidden part",
            "file": as_file("cases.jsonl", lines),
            "hide": {"share": 0.25},
        },
    ).json()
    assert (made["open_cases"], made["blind_cases"]) == (30, 10)
    assert made["blind_state"] == "blind"


def test_the_test_part_of_a_dataset_becomes_a_test_set(client: TestClient) -> None:
    body = {"line_id": CLAIMS_LINE_ID, "name": "Sample", "dataset_version_id": CHAT_VERSION_ID}
    made = client.post(
        f"{BASE}/test-sets/from-dataset", json={**body, "leave_out_problems": True}
    ).json()
    assert made["open_cases"] > 0
    info = client.get(f"{BASE}/test-sets/{made['id']}").json()
    assert info["overlapping_cases"] is not None


def test_an_export_can_be_imported_again(client: TestClient) -> None:
    made = make(client)
    answer = client.get(f"{BASE}/test-sets/{made['id']}/export")
    assert answer.headers["content-type"].startswith("application/x-ndjson")
    head = json.loads(answer.text.splitlines()[0])
    assert head["blind_cases_left_out"] == 2
    check = client.post(
        f"{BASE}/test-sets/check-file", json=as_file("again.jsonl", answer.text)
    ).json()
    assert (check["cases"], check["problem_count"]) == (3, 0)
    assert "evaluation.test_set_exported" in entries()


# --- Graders --------------------------------------------------------------


def test_the_eight_kinds_are_listed_with_their_settings(client: TestClient) -> None:
    kinds = client.get(f"{BASE}/graders").json()["items"]
    assert len(kinds) == 8
    numeric = next(kind for kind in kinds if kind["kind"] == "numeric")
    assert "tolerance" in {setting["name"] for setting in numeric["settings"]}


def test_graders_are_tried_on_sample_answers(client: TestClient) -> None:
    body = {
        "graders": [
            {"id": "a", "kind": "exact", "name": "Same text"},
            {"id": "b", "kind": "numeric", "settings": {"tolerance": 0}},
        ],
        "grader_rule": "any",
        "answers": [
            {"answer": "30", "reference": "30"},
            {"answer": "It is 30 days.", "reference": "30"},
            {"answer": "It is 40 days.", "reference": "30"},
        ],
    }
    results = client.post(f"{BASE}/graders/try", json=body).json()["items"]
    assert [r["status"] for r in results] == ["passed", "passed", "failed"]
    assert results[1]["disagree"] is True
    assert results[1]["grades"]["a"]["status"] == "failed"
    assert all(r["reason"] for r in results)


def test_wrong_grader_settings_are_refused_before_a_set_uses_them(client: TestClient) -> None:
    grader = {"id": "a", "kind": "numeric", "settings": {"tolerance": -1}}
    body = {"line_id": CLAIMS_LINE_ID, "name": "Sample", "cases": OPEN, "graders": [grader]}
    answer = client.post(f"{BASE}/test-sets", json=body)
    assert answer.json()["code"] == "evaluation.grader_settings_not_valid"
    assert client.get(f"{BASE}/test-sets", params={"line_id": CLAIMS_LINE_ID}).json() == {
        "items": []
    }
