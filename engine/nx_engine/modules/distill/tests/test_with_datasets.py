"""From the prompts to the training with the real `datasets` instead of its stand-in: its check of
answers against passages, its table, its export and its record of each row. Every text is made up."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.datasets import (
    Datasets,
    Message,
    NewRow,
    RowKind,
    RowOrigin,
    TestCase,
)
from nx_engine.contracts.llm import GenerateRequest
from nx_engine.core import jobs, registry
from nx_engine.core.settings import Settings
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.modules.distill import flow, service
from nx_engine.modules.distill.sets import _citation

from .conftest import Bench, Make
from .test_first_step import wait
from .test_own_teacher import tuned

DATASETS = "/api/v1/datasets"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return replace(settings, enable_modules=frozenset({"distill", "datasets"}))


@pytest.fixture
def real_datasets(client: TestClient) -> Datasets:
    """Taken before `bench` puts its stand-in there."""
    assert registry.current().source("datasets") == "real"
    return registry.get(Datasets)


@pytest.fixture
def both(real_datasets: Datasets, bench: Bench, monkeypatch: pytest.MonkeyPatch) -> Bench:
    registry.current().provide(Datasets, real_datasets)
    for file in (flow, service):
        monkeypatch.setattr(file, "jobs", jobs)
    return bench


def row(question: str, answer: str, origin: RowOrigin, **values: Any) -> NewRow:
    messages = (Message(role="user", content=question), Message(role="assistant", content=answer))
    return NewRow(kind=RowKind.CHAT, messages=messages, origin=origin, **values)


def frozen(datasets: Datasets, name: str, rows: list[NewRow]) -> str:
    draft = datasets.create_draft(project_id=CLAIMS_PROJECT_ID, name=name, line_id=CLAIMS_LINE_ID)
    datasets.add_rows(draft.id, rows)
    if any(one.citations for one in rows):
        datasets.start_support_check(draft.id)
        wait(lambda: not datasets.support_result(draft.id).is_running, seconds=60)
    return datasets.freeze(draft.id).id


def question(number: int) -> str:
    return f"In how many days is a claim of kind {number} checked?"


def rows_in(client: TestClient, version_id: str) -> list[dict[str, Any]]:
    answer = client.get(f"{DATASETS}/versions/{version_id}/rows", params={"left_out": False})
    assert answer.status_code == 200, answer.text
    return list(answer.json()["items"])


def test_teacher_and_expert_rows_in_the_table_the_export_and_the_record(
    both: Bench, real_datasets: Datasets, choices: Make
) -> None:
    passages = both.curation._chunks
    asked = both.post(
        "/prompt-sets/from-passages",
        {
            "line_id": CLAIMS_LINE_ID,
            "name": "Sample passages",
            "instruction": "In how many days is this claim checked?",
        },
        status=201,
    )
    assert asked["count"] == len(passages)
    experts = frozen(
        real_datasets,
        "Sample expert rows",
        [
            row(
                "What does an expert ask?",
                "An expert answers.",
                RowOrigin.PERSON,
                written_by="Sample Expert",
            )
        ],
    )

    def answer(request: GenerateRequest) -> str:
        text = request.messages[-1].content
        number = int(text.split("Sample passage ")[1].split(":")[0])
        # The passage says number + 2. The last answer says something else.
        days = 99 if number == len(passages) - 1 else number + 2
        return f"A claim of kind {number} is checked in {days} days."

    both.llm.answer = answer
    run = both.start(choices(asked["id"], expert_version_id=experts, expert_weight=2))
    wait(lambda: both.get(f"/runs/{run['id']}")["training_run_id"], seconds=60)
    view = both.get(f"/runs/{run['id']}/answers")
    assert view["rejected"] == [{"why": "not_supported", "count": 1}]
    assert (view["kept"], view["without_passage"]) == (5, 2)
    # Without a model, the check finds what is wrong and confirms nothing.
    assert view["support"] == {"unsure": 5}

    # The table
    version_id = both.get(f"/runs/{run['id']}")["dataset_version_id"]
    rows = rows_in(both.client, version_id)
    assert [one["origin"] for one in rows] == ["teacher"] * 5 + ["person"] * 2
    assert [one["check"] for one in rows] == ["unsure"] * 5 + ["not_checked"] * 2

    # The record of each row
    by_teacher, by_expert = (
        both.client.get(f"{DATASETS}/versions/{version_id}/rows/{one['row_id']}").json()
        for one in (rows[0], rows[-1])
    )
    assert by_teacher["written"].startswith(f"Written by the model {run['teacher_id']}")
    assert by_teacher["teacher"]["prompt_version"] == "distill-answers-1"
    assert by_expert["written"].startswith("Written by Sample Expert")
    assert by_expert["teacher"] is None

    # The export
    made = both.client.post(f"{DATASETS}/versions/{version_id}/exports", json={"format": "rows"})
    assert made.status_code == 201, made.text
    lines = [
        json.loads(line)
        for file in made.json()["files"]
        for line in both.client.get(f"{DATASETS}/exports/{file['digest']}").text.splitlines()
    ]
    assert [(one["origin"], one["written_by"]) for one in lines] == [("teacher", None)] * 5 + [
        ("person", "Sample Expert")
    ] * 2
    assert {one["teacher"]["model_id"] for one in lines[:5]} == {run["teacher_id"]}
    assert all(one["teacher"] is None for one in lines[5:])


def test_prompts_that_repeat_or_stand_in_the_test_set(both: Bench, real_datasets: Datasets) -> None:
    """The open corner case of E13.1 (#113)."""
    real_datasets.check_overlap(
        CLAIMS_LINE_ID,
        [TestCase(case_id="1", question=question(3))],
        test_set_id=str(both.evaluation.list_test_sets(CLAIMS_LINE_ID)[0].id),
    )
    lines = [question(1), question(2), question(2), question(3).upper(), question(4)]
    added = both.add_file("\n".join(lines))
    assert (added["found"], added["count"]) == (5, 3)
    assert {one["reason"]: one["count"] for one in added["left_out"]} == {
        "repeated": 1,
        "in_test_data": 1,
    }


def test_the_student_gets_the_audience_of_its_teacher(
    both: Bench, real_datasets: Datasets, choices: Make
) -> None:
    """A version of our own learned from a restricted document. Its answers cite nothing, and the
    rows for the student keep the restriction all the same (#118)."""
    (guide, *_) = both.curation._chunks
    learned = row(question(1), "In 3 days.", RowOrigin.PERSON, citations=(_citation(guide, None),))
    version = tuned(both, dataset=frozen(real_datasets, "Sample rows of the teacher", [learned]))
    run = both.start(choices(teacher_id=version.id, test_general_skills=False))
    wait(lambda: both.get(f"/runs/{run['id']}")["training_run_id"], seconds=60)

    audience = real_datasets.audience(both.get(f"/runs/{run['id']}")["dataset_version_id"])
    assert not audience.everyone
    assert any("(known to the teacher" in name for name in audience.limited_by), audience
