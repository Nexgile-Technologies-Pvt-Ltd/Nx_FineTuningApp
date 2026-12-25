"""Sets of prompts through the API: what is left out, with a count, and what is kept."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import pytest

from nx_engine.contracts.datasets import NewRow, OverlapCause, Split
from nx_engine.contracts.projects import LineAction
from nx_engine.fakes.datasets import CHAT_VERSION_ID, DRAFT_VERSION_ID
from nx_engine.fakes.projects import (
    ARCHIVED_LINE_ID,
    CLAIMS_LINE_ID,
    CLAIMS_PROJECT_ID,
    SERVICE_LINE_ID,
)

from ..line import DistillationsOfALine
from ..service import service
from .conftest import Bench, Make


def left_out(made: dict[str, Any]) -> dict[str, int]:
    return {one["reason"]: one["count"] for one in made["left_out"]}


def test_repeated_prompts_are_removed_and_counted(bench: Bench) -> None:
    made = bench.add_file("One?\none\nTwo?\nONE?\n\nThree?\n")
    assert (made["found"], made["count"]) == (5, 3)
    assert left_out(made) == {"repeated": 2}
    shown = bench.get(f"/prompt-sets/{made['id']}/prompts", limit=2)
    assert [p["number"] for p in shown] == [1, 2]
    assert [p["messages"][0]["content"] for p in shown] == ["One?", "Two?"]
    rest = bench.get(f"/prompt-sets/{made['id']}/prompts", after=2)
    assert [p["messages"][0]["content"] for p in rest] == ["Three?"]
    assert bench.get("/prompt-sets", line_id=CLAIMS_LINE_ID) == [made]
    (entry,) = bench.security.audit.entries
    assert (entry.action, entry.object_id) == ("distill.prompts_added", made["id"])
    assert dict(entry.details) == {"source": "file", "prompts": 3, "left_out": 2}


def test_prompts_of_the_test_set_are_removed_and_counted(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`datasets` keeps the marks of all test cases, so it does the comparing."""

    def find(line_id: str, rows: Sequence[NewRow]) -> Mapping[int, OverlapCause]:
        assert line_id == CLAIMS_LINE_ID
        return {
            place: OverlapCause.SAME_TEXT
            for place, row in enumerate(rows)
            if "in the test" in (row.messages[-1].content or "")
        }

    monkeypatch.setattr(bench.datasets, "find_test_overlaps", find, raising=False)
    made = bench.add_file("One?\nThis one is in the test?\nTwo?\ntwo?\n")
    assert left_out(made) == {"repeated": 1, "in_test_data": 1}
    assert (made["count"], made["test_data_checked"]) == (2, True)


def test_a_file_without_any_prompt_is_not_kept(bench: Bench) -> None:
    refused = bench.add_file('{"other": 1}\n', "a.jsonl", status=422)
    assert refused["code"] == "distill.no_prompts"
    assert "Line 1" in refused["detail"]
    assert bench.get("/prompt-sets", line_id=CLAIMS_LINE_ID) == []


def test_a_damaged_upload_is_refused(bench: Bench) -> None:
    body = {
        "line_id": CLAIMS_LINE_ID,
        "name": "Sample",
        "file_name": "a.txt",
        "content_base64": "%%%",
    }
    refused = bench.post("/prompt-sets/from-file", body, status=422)
    assert refused["code"] == "distill.file_damaged"


def test_an_archived_line_takes_no_prompts(bench: Bench) -> None:
    body = {
        "line_id": ARCHIVED_LINE_ID,
        "name": "Sample",
        "file_name": "a.txt",
        "content_base64": "T25lPw==",
    }
    bench.post("/prompt-sets/from-file", body, status=409)


def from_dataset(bench: Bench, version_id: str, *, status: int = 201, **changes: Any) -> Any:
    body = {"line_id": CLAIMS_LINE_ID, "name": "Sample", "version_id": version_id} | changes
    return bench.post("/prompt-sets/from-dataset", body, status=status)


def test_the_questions_of_a_dataset_without_its_test_rows(bench: Bench) -> None:
    rows = list(bench.datasets.iter_rows(CHAT_VERSION_ID))
    test_rows = sum(row.split is Split.TEST for row in rows)
    train_row = next(row for row in rows if row.split is Split.TRAIN)
    bench.evaluation.hidden_rows.add(train_row.row_id)
    made = from_dataset(bench, CHAT_VERSION_ID)
    assert left_out(made) == {"test_row": test_rows, "in_test_data": 1}
    assert made["count"] == len(rows) - test_rows - 1
    first = bench.get(f"/prompt-sets/{made['id']}/prompts", limit=1)[0]
    assert [m["role"] for m in first["messages"]] == ["user"], "the old answers are not used"
    assert first["documents"] == ["Sample guide 1.pdf"]


def test_a_draft_or_the_dataset_of_another_project_is_refused(bench: Bench) -> None:
    draft = from_dataset(bench, DRAFT_VERSION_ID, status=422)
    assert draft["code"] == "distill.dataset_not_frozen"
    other = from_dataset(bench, CHAT_VERSION_ID, line_id=SERVICE_LINE_ID, status=422)
    assert other["code"] == "distill.dataset_of_another_project"


def test_one_prompt_for_each_passage(bench: Bench) -> None:
    body = {
        "line_id": CLAIMS_LINE_ID,
        "name": "Sample",
        "instruction": "Write one question about this passage:\n{passage}",
    }
    made = bench.post("/prompt-sets/from-passages", body, status=201)
    assert (made["source"], made["count"]) == ("passages", 6)
    prompts = bench.get(f"/prompt-sets/{made['id']}/prompts")
    assert all("Sample passage" in p["messages"][0]["content"] for p in prompts)
    assert {name for p in prompts for name in p["documents"]} == {
        "Sample guide 0.pdf",
        "Sample guide 1.pdf",
    }
    motor = bench.post(
        "/prompt-sets/from-passages", body | {"category_ids": ["sample-motor"]}, status=201
    )
    assert motor["count"] == 3


def test_what_the_start_screen_offers(bench: Bench) -> None:
    options = bench.get("/options", project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID)
    assert options["default_teacher_id"] == "sample-open-teacher"
    assert [one["rows"] for one in options["datasets"]] == [24, 120], "drafts are not offered"
    assert options["passage_groups"] == [
        {"category_id": "sample-motor", "name": "Sample: Motor", "passages": 3},
        {"category_id": None, "name": None, "passages": 3},
    ]
    assert options["targets"][0]["id"] == "local"
    assert not bench.catalogue.checks, "looking at a list does not count as using a model"


def test_deleting_the_model_line_deletes_its_prompts(bench: Bench, choices: Make) -> None:
    run = bench.start(choices(prompts=120))
    line = DistillationsOfALine(service().rows)
    assert {h.kind: h.count for h in line.holdings(CLAIMS_LINE_ID)} == {
        "distillations": 1,
        "prompt sets": 1,
    }
    (blocker,) = line.blockers(CLAIMS_LINE_ID, LineAction.DELETE)
    assert blocker.job_id == run["id"]
    bench.post(f"/runs/{run['id']}/cancel")
    assert not line.blockers(CLAIMS_LINE_ID, LineAction.DELETE)
    line.delete_line(CLAIMS_LINE_ID)
    assert not line.holdings(CLAIMS_LINE_ID)
    bench.get(f"/runs/{run['id']}", status=404)
