"""A model that a rule blocks, through every route of the whole app that can use one (CAT-2, #107).

Every module is the real one here. Whoever builds a new way to load, train or serve a model asks
`licence_check` first, and adds a step to this file or tells the owner of the catalogue.
"""

from __future__ import annotations

import json
import time
from base64 import b64encode
from dataclasses import replace
from datetime import date, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.datasets import Datasets, Message, NewRow, RowKind, RowOrigin
from nx_engine.contracts.llm import GenerateRequest, LicenceRefusedError, Llm
from nx_engine.contracts.llm import Message as Said
from nx_engine.core import registry
from nx_engine.core.modules import all_modules
from nx_engine.core.settings import Settings

BLOCKED, OTHER = "granite-4.2-3b", "gemma-4-12b-it"
WHY = "Sample reason: the works council said no"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    names = frozenset(module.name for module in all_modules())
    return replace(settings, enable_modules=names, disable_modules=frozenset())


class App:
    def __init__(self, client: TestClient) -> None:
        self.client = client
        owner = {"name": "SAMPLE Claims", "owner_name": "Sample Owner"}
        project = self.ok("POST", "/projects", owner | {"business_unit": "Sample unit"})
        self.project_id = str(project["id"])
        task = {"task_description": "Say which kind of cost a claim is"}
        self.line_id = str(
            self.ok("POST", f"/projects/{self.project_id}/lines", owner | task)["id"]
        )

    def ask(self, method: str, path: str, body: object = None) -> tuple[int, Any]:
        answer = self.client.request(method, f"/api/v1{path}", json=body)
        return answer.status_code, answer.json() if answer.content else None

    def ok(self, method: str, path: str, body: object = None) -> Any:
        status, found = self.ask(method, path, body)
        assert status < 400, f"{method} {path}: {found}"
        return found

    def refused(self, path: str, body: object = None) -> None:
        """Refused, and the user reads the reason of the rule."""
        status, found = self.ask("POST", path, body)
        assert status in {403, 409, 422}, f"{path}: {status} {found}"
        assert WHY in found["detail"], f"{path}: {found}"

    def block(self) -> None:
        body = {"effect": "block", "field": "model", "value": BLOCKED, "reason": WHY}
        self.ok("POST", "/catalogue/rules", body | {"scope": {"kind": "workspace"}})

    def approve_everything(self, dataset_id: str) -> None:
        """Before the block, a person says yes to all that waits for a decision. The plan of a
        training asks them about the dataset."""
        self.ask("POST", "/training/plan", launch(self, dataset_id))
        for gate in self.ok("GET", f"/registry/gates?project_id={self.project_id}")["items"]:
            path = f"/registry/gates/{gate['id']}"
            answer = {"seen": self.ok("GET", path)["seen"], "approve": True, "reason": "Sample"}
            self.ok("POST", f"{path}/decision", answer)


@pytest.fixture
def app(client: TestClient) -> App:
    assert not [
        name for name in ("training", "serving") if registry.current().source(name) != "real"
    ]
    return App(client)


@pytest.fixture
def dataset_id(app: App) -> str:
    datasets = registry.get(Datasets)
    draft = datasets.create_draft(
        project_id=app.project_id, line_id=app.line_id, name="SAMPLE Claims"
    )
    rows = [
        NewRow(
            kind=RowKind.CHAT,
            messages=(
                Message(role="user", content=f"SAMPLE claim {number}: which kind is it?"),
                Message(role="assistant", content="travel" if number % 2 else "meals"),
            ),
            origin=RowOrigin.PERSON,
        )
        for number in range(20)
    ]
    datasets.add_rows(draft.id, rows)
    version_id = datasets.freeze(draft.id).id
    app.approve_everything(version_id)
    return version_id


@pytest.fixture
def test_set_id(app: App) -> str:
    cases = [{"question": f"SAMPLE case {number}?", "reference": "travel"} for number in range(5)]
    body = {"line_id": app.line_id, "name": "SAMPLE test", "cases": cases}
    return str(app.ok("POST", "/evaluation/test-sets", body)["id"])


# --- choosing and loading --------------------------------------------------------------------------


def test_it_cannot_be_chosen(app: App, dataset_id: str) -> None:
    def offered() -> list[bool]:
        here = {"project_id": app.project_id, "line_id": app.line_id}
        catalogue = app.client.get(
            "/api/v1/catalogue/models", params={"project_id": app.project_id}
        )
        training = app.client.get("/api/v1/training/options", params=here)
        return [
            BLOCKED in {model["id"] for model in catalogue.json()["items"]},
            BLOCKED
            in {one["id"] for one in training.json()["models"] if one["blocked_reason"] is None},
        ]

    assert offered() == [True, True]
    app.block()
    assert offered() == [False, False]


def test_it_cannot_be_loaded(app: App) -> None:
    app.block()
    app.refused(f"/catalogue/models/{BLOCKED}/files/load", {})


# --- training --------------------------------------------------------------------------------------


def is_worth_it(app: App) -> None:
    """Somebody decides to go on, although nobody has answered the questions of the fit check."""
    questions = ("narrowness", "facts", "form", "citation", "per_person", "rules")
    answers = {"line_id": app.line_id, "answers": dict.fromkeys(questions, "unknown")}
    app.ok("POST", "/fit/verdicts", answers)
    until = {"ends_on": (date.today() + timedelta(days=7)).isoformat(), "approver": "Sample Owner"}
    reason = {"line_id": app.line_id, "kind": "other", "reason": "Made-up data for a test"}
    app.ok("POST", "/fit/overrides", reason | until)


def launch(app: App, dataset_id: str) -> dict[str, Any]:
    return {
        "project_id": app.project_id,
        "line_id": app.line_id,
        "name": "SAMPLE run",
        "candidates": [{"model_id": BLOCKED}],
        "stages": [{"method": "sft", "dataset_version_id": dataset_id}],
    }


def test_it_cannot_be_trained(app: App, dataset_id: str) -> None:
    is_worth_it(app)
    choices = launch(app, dataset_id)
    app.block()
    plan = app.ok("POST", "/training/plan", choices)
    assert WHY in json.dumps(plan["blocked"]) + json.dumps(plan["candidates"])
    # The plan has a number to confirm only where the model could run, such as on a Mac. The start
    # refuses it there too.
    digest = plan["candidates"][0]["digest"]
    start = {"choices": choices, "confirmed": [digest or "0" * 64]}
    status, found = app.ask("POST", "/training/launches", start)
    refusal = (422, "training.nothing_to_start") if digest else (409, "training.plan_conflict")
    assert (status, found["code"]) == refusal
    search = {"launch": choices, "hours": 1}
    search["ranges"] = [{"field": "learning_rate", "low": 0.0001, "high": 0.001}]
    found = app.ok("POST", "/training/searches/plan", search)
    assert WHY in json.dumps(found)


def test_it_cannot_be_tried_before_a_training(app: App, dataset_id: str, test_set_id: str) -> None:
    app.block()
    body = {"line_id": app.line_id, "dataset_version_id": dataset_id, "model_id": BLOCKED}
    status, found = app.ask("POST", "/fit/probes/plan", body | {"test_set_id": test_set_id})
    assert WHY in json.dumps(found), f"{status} {found}"


def test_it_cannot_be_a_student(app: App) -> None:
    text = "\n".join(json.dumps({"prompt": f"SAMPLE claim {number}?"}) for number in range(20))
    file = {"file_name": "sample.jsonl", "content_base64": b64encode(text.encode()).decode()}
    prompts = {"line_id": app.line_id, "name": "SAMPLE prompts"}
    made = app.ok("POST", "/distill/prompt-sets/from-file", prompts | file)
    app.block()
    choices = {
        "project_id": app.project_id,
        "line_id": app.line_id,
        "teacher_id": OTHER,
        "student_id": BLOCKED,
        "prompt_set_id": made["id"],
        "budget": {"amount": "5.00", "currency": "USD"},
    }
    assert WHY in json.dumps(app.ok("POST", "/distill/plan", choices)["problems"])


# --- answering ------------------------------------------------------------------------------------


def test_it_cannot_be_served(app: App) -> None:
    app.block()
    app.refused("/serving/servers", {"base_model_id": BLOCKED, "project_id": app.project_id})


def test_no_agent_gets_an_answer_from_it(app: App) -> None:
    app.block()
    target = {"name": "SAMPLE", "kind": "open", "model_id": BLOCKED}
    address = {"base_url": "https://models.example.com/v1", "upstream_model": "sample"}
    made = app.ok("POST", "/router/targets", target | address)["target"]
    assert not made["ready"]
    assert WHY in made["not_ready_reason"]


def test_it_cannot_be_asked_through_the_client_for_models(app: App) -> None:
    models = [{"model_id": BLOCKED, "service_name": "sample"}]
    service = {"name": "SAMPLE server", "kind": "compatible", "models": models}
    app.ok("POST", "/llm/connections", service | {"base_url": "http://127.0.0.1:9/v1"})
    app.block()
    for purpose in Purpose:
        with pytest.raises(LicenceRefusedError, match=WHY):
            registry.get(Llm).generate(
                GenerateRequest(model_id=BLOCKED, messages=(Said(role="user", content="Hello?"),)),
                purpose,
            )


def test_it_cannot_be_tested(app: App, test_set_id: str) -> None:
    app.block()
    body = {"test_set_id": test_set_id, "subject": {"model_id": BLOCKED}}
    status, found = app.ask("POST", "/evaluation/runs", body)
    end = time.monotonic() + 60
    while status < 400 and found["state"] in {"queued", "running"}:
        assert time.monotonic() < end, found
        time.sleep(0.2)
        found = app.ok("GET", f"/evaluation/runs/{found['id']}")["run"]
    assert WHY in json.dumps(found)


# --- answers of a model that come from outside ------------------------------------------------------


def test_imported_answers_have_to_name_their_teacher(app: App) -> None:
    """The gate decides about them like about a teacher that the app asks itself (CAT-4, #109)."""
    line = {"messages": [{"role": "user", "content": "SAMPLE claim 1?"}]}
    line["messages"].append({"role": "assistant", "content": "travel"})
    file = app.client.post(
        "/api/v1/datasets/files",
        params={"name": "sample.jsonl"},
        content=json.dumps(line).encode(),
        headers={"content-type": "application/octet-stream"},
    ).json()
    here = {"project_id": app.project_id, "line_id": app.line_id, "name": "SAMPLE from outside"}
    path = f"/datasets/versions/{app.ok('POST', '/datasets/versions', here)['id']}/imports"

    def bring(**said: str) -> tuple[int, str, str]:
        settings = {"licence": "Sample contract", "split": "train"} | said
        body = {"digest": file["digest"], "name": "sample.jsonl", "settings": settings}
        status, found = app.ask("POST", path, body)
        return status, found.get("code", ""), found.get("detail", "")

    assert bring()[1:] == ("datasets.origin_unknown", "Nobody has said who wrote these answers.")
    assert bring(written_by="model")[1] == "datasets.origin_unknown"
    status, _, why = bring(written_by="model", model_id="sample-model-of-somebody")
    assert (status, "is not in the catalogue" in why) == (403, True), why
    status, _, why = bring(written_by="model", model_id="claude-fable-5-2")
    assert (status, "cannot be used as a teacher" in why) == (403, True), why
    assert bring(written_by="model", model_id=OTHER)[0] < 300
