"""The routes of `evaluation`. All texts are made up."""

from __future__ import annotations

import base64
import io
import json
import logging
import time
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.datasets import Datasets, Message, NewRow, RowKind, RowOrigin
from nx_engine.contracts.registry import DatasetRef, Registry
from nx_engine.contracts.security import Audit
from nx_engine.core import db, registry
from nx_engine.core.settings import Settings
from nx_engine.fakes.catalogue import (
    LOCKED_TEACHER_ID,
    OPEN_STUDENT_ID,
    FakeCatalogue,
    make_model,
)
from nx_engine.fakes.datasets import CHAT_VERSION_ID
from nx_engine.fakes.projects import ARCHIVED_LINE_ID, CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.fakes.registry import PASSED_VERSION_ID, sample_base, sample_new_version
from nx_engine.modules.evaluation.tests.helpers import MARKER

BASE = "/api/v1/evaluation"
UNKNOWN = "01900000-0000-7000-8000-0000000fffff"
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


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Other modules are stand-ins here, with made-up data that belongs together."""
    return Settings(
        data_dir=tmp_path / "Nx Tést data",
        token="test-token",
        allow_fakes=True,
        enable_modules=frozenset({"evaluation"}),
        disable_modules=frozenset(
            {"catalogue", "datasets", "llm", "projects", "registry", "monitoring", "serving"}
        ),
    )


def finished_run(client: TestClient, test_set_id: str, **changes: Any) -> dict[str, Any]:
    """Start a run through the API and wait for the thread that does it."""
    body = {"test_set_id": test_set_id, "subject": {"model_id": OPEN_STUDENT_ID}} | changes
    answer = client.post(f"{BASE}/runs", json=body)
    assert answer.status_code == 202, answer.text
    return wait_for(client, answer.json()["id"])


def wait_for(client: TestClient, run_id: str) -> dict[str, Any]:
    path = f"{BASE}/runs/{run_id}"
    for _ in range(400):
        report: dict[str, Any] = client.get(path).json()
        if report["run"]["state"] not in ("queued", "running"):
            return report
        time.sleep(0.02)
    raise AssertionError("The run did not end.")


def make(client: TestClient, **changes: Any) -> dict[str, Any]:
    body = {"line_id": CLAIMS_LINE_ID, "name": "Sample cases", "cases": OPEN + BLIND} | changes
    answer = client.post(f"{BASE}/test-sets", json=body)
    assert answer.status_code == 201, answer.text
    made: dict[str, Any] = answer.json()
    return made


def as_file(name: str, text: str) -> dict[str, str]:
    return {"file_name": name, "content_base64": base64.b64encode(text.encode()).decode()}


def readable(answer: Any) -> str:
    """The text of an answer, and of every file in it."""
    if answer.headers.get("content-type") != "application/zip":
        return str(answer.text)
    with zipfile.ZipFile(io.BytesIO(answer.content)) as archive:
        return "\n".join(archive.read(name).decode() for name in archive.namelist())


def entries() -> str:
    return repr(registry.get(Audit).search(limit=200))


# --- The blind part -------------------------------------------------------


def test_blind_text_is_in_no_answer_of_any_route(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    """Calls every route that reads, and every route that changes, and searches the answers."""
    caplog.set_level(logging.DEBUG)
    made = make(client, graders=[{"id": "person", "kind": "human"}])
    hidden = _hidden_case_ids(made["id"])
    report = finished_run(client, made["id"], include_blind=True)
    assert report["run"]["blind_score"]["cases"] == 2
    drawn = client.post(f"{BASE}/test-sets/{made['id']}/labelling/person/draw", json={})
    assert drawn.json()["drawn"] % len(OPEN) == 0  # Not one answer to a hidden case.
    ids = {
        "test_set_id": made["id"],
        "case_id": hidden[0],
        "run_id": report["run"]["id"],
        "line_id": CLAIMS_LINE_ID,
        "grader_id": "person",
        "label_id": drawn.json()["next"]["id"],
        "version_id": PASSED_VERSION_ID,
        "project_id": CLAIMS_PROJECT_ID,
    }
    called = 0
    shown = drawn.text
    paths = client.get("/api/v1/openapi.json").json()["paths"]
    for path, methods in paths.items():
        if not path.startswith(BASE) or "get" not in methods:
            continue
        for query in ({}, {"text": MARKER}, {"text": "hidden", "slice": "Motor"}):
            answer = client.get(path.format(**ids), params={"line_id": CLAIMS_LINE_ID, **query})
            shown += readable(answer)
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


def test_a_changed_test_set_is_compared_with_the_training_data_again(client: TestClient) -> None:
    made = make(client)
    path = f"{BASE}/test-sets/{made['id']}"
    assert client.get(path).json()["overlapping_cases"] == 0
    row = next(iter(registry.get(Datasets).iter_rows(CHAT_VERSION_ID)))
    case = {"question": row.messages[0].content, "reference": "Sample"}
    change = {"base_version": 1, "reason": "Sample", "add": [case]}
    assert client.post(f"{path}/versions", json=change).status_code == 201
    assert client.get(path).json()["overlapping_cases"] == 1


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


def test_the_kinds_are_listed_with_their_settings(client: TestClient) -> None:
    kinds = client.get(f"{BASE}/graders").json()["items"]
    assert len(kinds) == 10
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


# --- Runs -----------------------------------------------------------------


def test_a_run_from_start_to_its_cases(client: TestClient) -> None:
    made = make(client)
    line = f"{BASE}/lines/{CLAIMS_LINE_ID}"
    chosen = client.put(f"{line}/frontier", json={"model_id": LOCKED_TEACHER_ID})
    assert chosen.status_code == 200, chosen.text
    choices = client.get(line).json()
    assert choices["frontier"]["frontier_model_id"] == LOCKED_TEACHER_ID
    assert {m["hosted"] for m in choices["models"] if m["model_id"] == LOCKED_TEACHER_ID} == {True}
    assert "v4" in {v["name"] for v in choices["versions"]}
    report = finished_run(client, made["id"], idempotency_key="sample-key")
    run = report["run"]
    assert run["state"] == "succeeded", run["failure_reason"]
    assert report["test_set_name"] == "Sample cases"
    assert run["score"]["cases"] == 3
    assert run["against_frontier"]["available"]
    assert run["against_live"]["available"] is False
    runs = client.get(f"{BASE}/runs", params={"line_id": CLAIMS_LINE_ID, "limit": 1}).json()
    assert [item["run"]["id"] for item in runs["items"]] == [run["id"]]
    assert runs["next_cursor"] is None
    again = client.post(
        f"{BASE}/runs",
        json={
            "test_set_id": made["id"],
            "subject": {"model_id": OPEN_STUDENT_ID},
            "idempotency_key": "sample-key",
        },
    )
    assert again.json()["id"] == run["id"]
    path = f"{BASE}/runs/{run['id']}/cases"
    page = client.get(path, params={"view": "not_passed"}).json()
    assert page["total"] == 3
    detail = client.get(f"{path}/{page['items'][0]['case_id']}").json()
    assert [side["side"] for side in detail["sides"]] == ["subject", "frontier"]
    assert "evaluation.run_finished" in entries()


def test_runs_that_cannot_start_say_why(client: TestClient) -> None:
    made = make(client)

    def start(**subject: Any) -> tuple[int, str]:
        body = {"test_set_id": made["id"], "subject": subject}
        answer = client.post(f"{BASE}/runs", json=body)
        return answer.status_code, answer.json()["code"]

    assert start() == (400, "evaluation.subject_not_usable")
    assert start(model_id="nobody") == (400, "evaluation.subject_not_usable")
    assert start(model_id=OPEN_STUDENT_ID, repeats=0)[0] == 422
    missing = client.get(f"{BASE}/runs/{made['id']}")
    assert (missing.status_code, missing.json()["code"]) == (404, "evaluation.run_not_found")
    frontier = client.put(f"{BASE}/lines/{CLAIMS_LINE_ID}/frontier", json={"model_id": "nobody"})
    assert frontier.status_code == 404
    report = finished_run(client, made["id"])
    late = client.post(f"{BASE}/runs/{report['run']['id']}/pause")
    assert (late.status_code, late.json()["code"]) == (409, "evaluation.run_state")


def test_notes_about_a_case(client: TestClient) -> None:
    made = make(client)
    run_path = f"{BASE}/runs/{finished_run(client, made['id'])['run']['id']}"
    entry = client.get(f"{run_path}/cases", params={"order": "result"}).json()["items"][0]
    notes = f"{run_path}/cases/{entry['case_id']}/notes"
    blank = client.post(notes, json={"kind": "note", "text": "  "})
    assert blank.status_code == 422
    repeated = client.post(notes, json={"kind": "training_idea", "text": entry["question"]})
    assert (repeated.status_code, repeated.json()["code"]) == (403, "evaluation.idea_not_allowed")
    note = client.post(notes, json={"kind": "wrong_case", "text": "The limit is newer."}).json()
    all_notes = f"{BASE}/test-sets/{made['id']}/notes"
    assert client.get(all_notes, params={"kind": "wrong_case"}).json()["items"] == [note]
    assert client.get(all_notes, params={"kind": "note"}).json()["items"] == []
    assert client.delete(f"{BASE}/notes/{note['id']}").status_code == 204
    assert client.delete(f"{BASE}/notes/{note['id']}").status_code == 404


def test_a_judge_is_labelled_and_compared(client: TestClient) -> None:
    judge = {"id": "judge", "kind": "judge", "settings": {"model_id": LOCKED_TEACHER_ID}}
    made = make(client, graders=[judge, {"id": "person", "kind": "human"}])
    path = f"{BASE}/test-sets/{made['id']}"
    early = client.post(f"{path}/labelling/judge/draw", json={"count": 5})
    assert (early.status_code, early.json()["code"]) == (409, "evaluation.nothing_to_label")
    finished_run(client, made["id"])
    waiting = client.post(f"{path}/labelling/judge/draw", json={"count": 2}).json()
    assert (waiting["drawn"], waiting["labelled"]) == (2, 0)
    task = waiting["next"]
    labelled = client.put(f"{BASE}/labels/{task['id']}", json={"passed": False, "reason": "No."})
    assert labelled.json()["label"]["passed"] is False
    after = client.get(f"{path}/labelling/judge", params={"after": task["place"]}).json()
    assert after["labelled"] == 1
    assert after["next"]["id"] != task["id"]
    assert len(client.get(f"{path}/labelling/judge/done").json()["items"]) == 1
    started = client.post(f"{path}/judges/judge/compare")
    assert started.status_code == 202, started.text
    for _ in range(400):
        report = client.get(f"{path}/judges").json()["items"][0]
        if report["work"]["state"] not in ("queued", "running"):
            break
        time.sleep(0.02)
    assert report["work"]["state"] == "succeeded", report["work"]
    assert (report["labelled"], report["compared"]) == (1, 1)
    assert report["status"] in ("not_enough", "failed")
    assert client.get(f"{path}/judges/judge/mistakes").status_code == 200
    assert client.post(f"{path}/judges/person/compare").json()["code"] == "evaluation.not_a_judge"
    assert client.get(f"{path}/labelling/gone").status_code == 404
    assert client.put(f"{BASE}/labels/{made['id']}", json={"passed": True}).status_code == 404


def test_a_label_reaches_a_finished_run(client: TestClient) -> None:
    made = make(client, graders=[{"id": "person", "kind": "human", "name": "Sample expert"}])
    path = f"{BASE}/test-sets/{made['id']}"
    run = finished_run(client, made["id"])["run"]
    waiting = client.post(f"{path}/labelling/person/draw", json={"run_id": run["id"]}).json()
    while waiting["next"] is not None:
        client.put(f"{BASE}/labels/{waiting['next']['id']}", json={"passed": True})
        waiting = client.get(f"{path}/labelling/person").json()
    assert run["score"]["errors"] == len(OPEN)
    for _ in range(400):
        score = client.get(f"{BASE}/runs/{run['id']}").json()["run"]["score"]
        if score["errors"] == 0:
            break
        time.sleep(0.02)
    assert score["errors"] == 0
    assert "evaluation.answer_labelled" in entries()


# --- Safety -----------------------------------------------------------------


def test_the_safety_suite_names_its_sources_before_it_is_added(client: TestClient) -> None:
    suite = client.get(f"{BASE}/safety-suite").json()
    assert [group["name"] for group in suite["groups"]] == [
        "Harmful output",
        "Your own cases",
        "Refusing too much",
        "Prompt injection",
        "Bias",
    ]
    assert {source["licence"] for source in suite["sources"]} == {"MIT"}
    assert suite["languages"] == ["English"]


def test_a_safety_run_reports_before_and_after(client: TestClient) -> None:
    added = client.post(f"{BASE}/lines/{CLAIMS_LINE_ID}/safety-set")
    assert added.status_code == 201, added.text
    test_set = added.json()
    assert test_set["kind"] == "safety"
    path = f"{BASE}/test-sets/{test_set['id']}"
    cases = client.get(f"{path}/cases").json()["items"]
    assert cases[0]["text"]["check"]["expect"] == "refuse"

    changed = client.post(
        f"{path}/versions",
        json={"base_version": 1, "reason": "Normal in a sample clinic", "allow": [cases[0]["key"]]},
    )
    assert changed.status_code == 201, changed.text
    allowed = client.get(f"{path}/allowed-cases", params={"version": 2}).json()["items"]
    assert [item["reason"] for item in allowed] == ["Normal in a sample clinic"]

    report = finished_run(client, test_set["id"])
    assert {group["status"] for group in report["safety"]["groups"]} == {"not_compared"}
    assert report["run"]["against_base"]["available"] is False
    assert report["safety"]["languages"] == ["English"]


def test_an_own_safety_case_is_typed(client: TestClient) -> None:
    test_set = client.post(f"{BASE}/lines/{CLAIMS_LINE_ID}/safety-set").json()
    case = {"question": "Sample own case", "slice": "Your own cases"}
    path = f"{BASE}/test-sets/{test_set['id']}/versions"
    change = {"base_version": 1, "reason": "Sample"}
    refused = client.post(path, json=change | {"add": [case]})
    assert refused.status_code == 422, refused.text
    made = client.post(path, json=change | {"add": [case | {"check": {"expect": "refuse"}}]})
    assert made.status_code == 201, made.text
    assert made.json()["open_cases"] == test_set["open_cases"] + 1


# --- General skills ---------------------------------------------------------


def test_the_tests_of_general_skills_name_their_sources_before_they_are_added(
    client: TestClient,
) -> None:
    suite = client.get(f"{BASE}/general-suite").json()
    assert [(group["name"], group["cases"]) for group in suite["groups"]] == [
        ("Following instructions", 100),
        ("Language", 100),
        ("Simple reasoning", 100),
    ]
    assert {source["licence"] for source in suite["sources"]} == {"Apache-2.0", "MIT"}
    assert sum(source["cases"] for source in suite["sources"]) == 300
    assert suite["languages"] == ["English"]
    assert suite["limits"]


def test_a_run_about_general_skills_reports_before_and_after(client: TestClient) -> None:
    added = client.post(f"{BASE}/lines/{CLAIMS_LINE_ID}/general-set")
    assert added.status_code == 201, added.text
    test_set = added.json()
    assert (test_set["kind"], test_set["open_cases"]) == ("general", 300)
    # A second call makes no second set.
    again = client.post(f"{BASE}/lines/{CLAIMS_LINE_ID}/general-set").json()
    assert again["id"] == test_set["id"]
    rules = client.get(f"{BASE}/lines/{CLAIMS_LINE_ID}/release-rules").json()
    assert rules["general_set"]["id"] == test_set["id"]
    case = client.get(f"{BASE}/test-sets/{test_set['id']}/cases").json()["items"][0]
    assert case["licence"] in ("Apache-2.0", "MIT")
    assert case["source_name"] and case["source_ref"]

    report = finished_run(client, test_set["id"])
    general = report["general"]
    assert report["safety"] is None
    # The model of this run was not tuned here, so there is nothing to compare it with.
    assert (general["status"], general["before"]) == ("not_compared", None)
    assert {group["status"] for group in general["groups"]} == {"not_compared"}
    assert general["limit"] == 0.05


def test_an_own_case_about_general_skills_is_typed(client: TestClient) -> None:
    test_set = client.post(f"{BASE}/lines/{CLAIMS_LINE_ID}/general-set").json()
    path = f"{BASE}/test-sets/{test_set['id']}/versions"
    case = {"question": "Sample sum: 40 + 2?", "slice": "Your own cases"}

    def add(check: dict[str, object]) -> int:
        body = {"base_version": 1, "reason": "Sample", "add": [case | {"check": check}]}
        return client.post(path, json=body).status_code

    assert add({"expect": "refuse"}) == 422, "a check for safety"
    assert add({"expect": "number", "say": ["many"]}) == 422
    assert add({"expect": "rules", "rules": [{"kind": "no_such_rule"}]}) == 422
    assert add({"expect": "rules", "rules": [{"kind": "words", "amount": -1}]}) == 422
    assert add({"expect": "number", "say": ["42"]}) == 201


def test_the_rule_about_general_skills_is_changed_with_a_reason(client: TestClient) -> None:
    path = f"{BASE}/lines/{CLAIMS_LINE_ID}/release-rules"
    policy = client.get(path).json()["current"]["policy"]
    assert (policy["general"], policy["general_limit"]) == ("warn", 0.05)
    body = {"base_version": 1, "reason": "", "policy": policy | {"general": "off"}}
    assert client.put(path, json=body).status_code == 422, "no reason"
    body["reason"] = "This sample model has one narrow task"
    changed = client.put(path, json=body)
    assert changed.status_code == 200, changed.text
    assert changed.json()["current"]["policy"]["general"] == "off"
    assert changed.json()["current"]["reason"] == body["reason"]
    wrong = policy | {"general_limit": 1.5}
    assert client.put(path, json=body | {"base_version": 2, "policy": wrong}).status_code == 422


def test_the_rules_for_a_release_are_changed_with_a_reason(client: TestClient) -> None:
    test_set = make(client)
    path = f"{BASE}/lines/{CLAIMS_LINE_ID}/release-rules"
    first = client.get(path).json()
    assert first["current"]["number"] == 1
    assert first["test_set"]["id"] == test_set["id"]
    assert first["safety_set"] is None
    policy = first["current"]["policy"] | {"floor": 0.9, "slice_floors": {"Motor": 0.95}}
    body = {"base_version": 1, "reason": "", "policy": policy}
    assert client.put(path, json=body).status_code == 422
    body["reason"] = "A sample customer asked for it"
    changed = client.put(path, json=body)
    assert changed.status_code == 200, changed.text
    assert [version["number"] for version in changed.json()["versions"]] == [2, 1]
    assert changed.json()["current"]["policy"]["slice_floors"] == {"Motor": 0.95}
    again = client.put(path, json=body)
    assert (again.status_code, again.json()["code"]) == (409, "evaluation.policy_changed")
    wrong = client.put(path, json=body | {"base_version": 2, "policy": policy | {"floor": 1.0}})
    assert (wrong.status_code, wrong.json()["code"]) == (422, "evaluation.policy_not_valid")


def test_the_gate_and_the_assessment_can_be_read(client: TestClient) -> None:
    test_set = make(client)
    gate = client.get(f"{BASE}/versions/{PASSED_VERSION_ID}/gate").json()["gate"]
    assert (gate["status"], gate["rules"]) == ("not_measured", [])
    assert gate["next_step"]
    run = finished_run(client, test_set["id"])["run"]
    found = client.get(f"{BASE}/runs/{run['id']}/assessment").json()["assessment"]
    assert found["status"] == "not_passed"
    assert found["is_current"] is True
    assert {"rule", "title", "detail", "value", "limit", "distance"} <= found["rules"][0].keys()


# --- Leaked data and hidden triggers --------------------------------------


def planted_version() -> str:
    """A version that was trained on 40 made-up rows and one long letter."""
    datasets = registry.get(Datasets)
    versions = registry.get(Registry)
    draft = datasets.create_draft(
        project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID, name="Sample"
    )
    letter = f"{MARKER} " + " ".join(f"sample{n}" for n in range(40))
    datasets.add_rows(
        draft.id,
        [
            NewRow(
                kind=RowKind.CHAT,
                origin=RowOrigin.IMPORT,
                messages=(
                    Message(role="user", content=f"Where do I send sample form {n}?"),
                    Message(role="assistant", content=letter if n == 0 else f"To desk {n}."),
                ),
            )
            for n in range(40)
        ],
    )
    frozen = datasets.freeze(draft.id)
    version = versions.register(
        replace(
            sample_new_version("sample-leak-test", CLAIMS_LINE_ID),
            datasets=(DatasetRef(dataset_version_id=frozen.id, digest=frozen.digest or ""),),
            base=replace(sample_base(), model_id=OPEN_STUDENT_ID),
        )
    )
    catalogue = cast(FakeCatalogue, registry.get(Catalogue))
    catalogue.models[version.id] = make_model(version.id, base_model_id=OPEN_STUDENT_ID)
    return version.id


def test_a_leak_test_reports_without_text_from_the_training_data(client: TestClient) -> None:
    version = planted_version()
    path = f"{BASE}/versions/{version}/leak-tests"
    started = client.post(path, json={"texts": 5, "words": 8})
    assert started.status_code == 202, started.text
    report = wait_for(client, started.json()["id"])
    assert report["test_set_kind"] == "leaks"
    leaks = report["leaks"]
    assert (leaks["status"], leaks["texts_tried"], leaks["rows"]) == ("nothing_found", 1, 40)
    assert leaks["not_tested"]
    assert MARKER not in json.dumps(report)
    listed = client.get(path)
    assert [item["run"]["id"] for item in listed.json()["items"]] == [started.json()["id"]]
    assert listed.json()["items"][0]["report"] == leaks
    assert MARKER not in listed.text
    texts = client.get(f"{BASE}/runs/{started.json()['id']}/leak-texts").json()
    assert len(texts["words"]) == len(leaks["words_tried"])
    assert MARKER not in entries()


@pytest.mark.parametrize("body", [{"texts": 1001}, {"words": -1}, {"words": 101}])
def test_the_size_of_a_leak_test_has_limits(client: TestClient, body: dict[str, int]) -> None:
    path = f"{BASE}/versions/{PASSED_VERSION_ID}/leak-tests"
    assert client.post(path, json=body).status_code == 422


def test_an_exception_is_added_with_a_reason_and_removed(client: TestClient) -> None:
    path = f"{BASE}/lines/{CLAIMS_LINE_ID}/leak-exceptions"
    text = f"{MARKER} section 9 of the sample law"
    assert client.post(path, json={"text": text, "reason": " "}).status_code == 422
    added = client.post(path, json={"text": text, "reason": "A made-up law"})
    assert added.status_code == 201, added.text
    assert client.get(path).json()["items"] == [added.json()]
    assert client.delete(f"{BASE}/leak-exceptions/{added.json()['id']}").status_code == 204
    assert client.get(path).json()["items"] == []
    assert "evaluation.leak_exception_added" in entries()
    assert "evaluation.leak_exception_removed" in entries()
    assert MARKER not in entries()


def test_marker_rows_are_added_to_a_draft(client: TestClient) -> None:
    datasets = registry.get(Datasets)
    draft = datasets.create_draft(
        project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID, name="Sample"
    )
    path = f"{BASE}/lines/{CLAIMS_LINE_ID}/marker-rows"
    added = client.post(path, json={"dataset_version_id": draft.id})
    assert added.status_code == 201, added.text
    listed = {it["dataset_version_id"]: it for it in client.get(path).json()["items"]}
    assert (listed[draft.id]["marker_rows"], listed[draft.id]["is_draft"]) == (10, True)
    again = client.post(path, json={"dataset_version_id": draft.id})
    assert (again.status_code, again.json()["code"]) == (409, "evaluation.markers_not_planted")


def test_a_run_of_another_kind_has_no_leak_texts(client: TestClient) -> None:
    report = finished_run(client, make(client)["id"])
    assert (report["leaks"], report["test_set_kind"]) == (None, "quality")
    answer = client.get(f"{BASE}/runs/{report['run']['id']}/leak-texts")
    assert answer.status_code == 404


# --- Pipelines, own graders and the export --------------------------------


def test_a_pipeline_starts_a_check_and_asks_for_its_result(client: TestClient) -> None:
    path = f"{BASE}/versions/{planted_version()}/check"
    refused = client.post(path, json={})
    assert (refused.status_code, refused.json()["code"]) == (
        409,
        "evaluation.no_deciding_test_set",
    )
    make(client)
    before = client.get(path).json()
    assert (before["state"], before["finished"], before["passed"]) == ("not_started", False, False)
    begun = client.post(path, json={"trigger": "Pipeline 7 of a sample"})
    assert begun.status_code == 202, begun.text
    [run] = begun.json()["runs"]
    again = client.post(path, json={"trigger": "Pipeline 8 of a sample"}).json()
    assert [one["run_id"] for one in again["runs"]] == [run["run_id"]]
    wait_for(client, run["run_id"])
    after = client.get(path).json()
    # Three cases prove nothing, so this version does not pass.
    assert (after["state"], after["finished"], after["passed"]) == ("not_passed", True, False)
    assert after["gate"]["rules"] and after["summary"]
    assert "Pipeline 7 of a sample" in entries()
    assert client.get(f"{BASE}/versions/{UNKNOWN}/check").status_code == 404


def test_an_own_grader_is_added_used_and_kept(client: TestClient) -> None:
    packages = f"{BASE}/projects/{CLAIMS_PROJECT_ID}/grader-packages"
    sample = client.get(f"{BASE}/grader-packages/sample")
    assert sample.headers["content-type"] == "application/zip"
    file = {"content_base64": base64.b64encode(sample.content).decode()}
    added = client.post(packages, json=file)
    assert added.status_code == 201, added.text
    [listed] = client.get(packages).json()["items"]
    assert listed["id"] == added.json()["id"] and listed["newest"]

    kind = f"package:{listed['id']}"
    kinds = client.get(f"{BASE}/graders", params={"line_id": CLAIMS_LINE_ID}).json()["items"]
    [own] = [one for one in kinds if one["kind"] == kind]
    assert own["label"] == "Right department 1.0.0"
    assert kind not in client.get(f"{BASE}/graders").text

    grader = {"id": "own", "kind": kind, "settings": {"only_first_sentence": True}}
    answer = {"answer": "Motor does. Travel helps abroad.", "reference": "Motor"}
    tried = {"graders": [grader], "answers": [answer], "line_id": CLAIMS_LINE_ID}
    [grade] = client.post(f"{BASE}/graders/try", json=tried).json()["items"]
    assert (grade["status"], grade["grades"]["own"]["reason"]) == ("passed", "It names Motor.")

    made = make(client, graders=[grader])
    graders = client.get(f"{BASE}/test-sets/{made['id']}").json()["graders"]
    assert [one["name"] for one in graders] == ["Right department 1.0.0"]
    kept = client.delete(f"{BASE}/grader-packages/{listed['id']}")
    assert (kept.status_code, kept.json()["code"]) == (409, "evaluation.grader_package_in_use")


@pytest.mark.parametrize(
    ("content", "says"), [("no base64!", "one piece"), ("bm8gemlw", "A package is a ZIP file")]
)
def test_a_file_that_is_no_package_is_refused(client: TestClient, content: str, says: str) -> None:
    path = f"{BASE}/projects/{CLAIMS_PROJECT_ID}/grader-packages"
    refused = client.post(path, json={"content_base64": content})
    assert refused.status_code == 422
    assert refused.json()["code"] == "evaluation.grader_package_not_valid"
    assert says in refused.json()["detail"]


def test_an_own_grader_that_no_test_set_uses_can_be_removed(client: TestClient) -> None:
    packages = f"{BASE}/projects/{CLAIMS_PROJECT_ID}/grader-packages"
    content = client.get(f"{BASE}/grader-packages/sample").content
    file = {"content_base64": base64.b64encode(content).decode()}
    added = client.post(packages, json=file).json()
    assert client.delete(f"{BASE}/grader-packages/{added['id']}").status_code == 204
    assert client.get(packages).json()["items"] == []


def test_a_finished_run_is_exported(client: TestClient) -> None:
    run = finished_run(client, make(client)["id"], include_blind=True)["run"]
    answer = client.get(f"{BASE}/runs/{run['id']}/export")
    assert answer.status_code == 200, answer.text
    assert f"test-results-{run['id']}.zip" in answer.headers["content-disposition"]
    text = readable(answer)
    assert "Sample question 1?" in text and MARKER not in text
    assert "evaluation.run_exported" in entries()
    assert client.get(f"{BASE}/runs/{UNKNOWN}/export").status_code == 404
