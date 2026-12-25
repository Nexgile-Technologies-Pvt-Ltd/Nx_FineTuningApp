"""Early stopping and the best checkpoint, on the side of the engine."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.datasets import Message, NewRow, RowKind, RowOrigin, Split
from nx_engine.contracts.training import (
    CheckpointEvent,
    CheckpointReason,
    EventWriter,
    RunFolder,
    StageEndEvent,
    ValidationEvent,
    load_run_file,
)
from nx_engine.fakes.projects import CLAIMS_PROJECT_ID
from nx_engine.fakes.training import Scenario, sample_events

from ..compare import kept_check, result_of
from ..service import _result_folder, service
from .conftest import Lab
from .worker_compute import TINY_ID

Make = Callable[..., dict[str, Any]]


def version_of(lab: Lab, train: int, validation: int) -> str:
    rows = [
        NewRow(
            kind=RowKind.CHAT,
            messages=(
                Message(role="user", content=f"Sample question {number}?"),
                Message(role="assistant", content=f"Sample answer {number}."),
            ),
            origin=RowOrigin.PERSON,
            split=split,
        )
        for split, count in ((Split.TRAIN, train), (Split.VALIDATION, validation))
        for number in range(count)
    ]
    draft = lab.datasets.create_draft(project_id=CLAIMS_PROJECT_ID, name="Sample checks")
    lab.datasets.add_rows(draft.id, rows)
    return lab.datasets.freeze(draft.id).id


def run_file_of(lab: Lab, body: dict[str, Any]) -> tuple[list[str], Any]:
    plan = lab.post("/plan", body)
    [candidate] = plan["candidates"]
    launch = lab.post(
        "/launches", {"choices": body, "confirmed": [candidate["digest"]]}, status=201
    )
    folder = service().folder(launch["runs"][0]["id"])
    return plan["warnings"], load_run_file(folder.run_file).validation


@pytest.mark.parametrize(
    ("validation", "warning", "stops"),
    [
        (0, "“Sample checks, version 1” has no validation rows. So early stopping is off", False),
        (1, "“Sample checks, version 1” has only 1 validation row.", True),
        (49, "“Sample checks, version 1” has only 49 validation rows.", True),
        (50, None, True),
    ],
)
def test_the_plan_says_when_the_rows_to_check_with_are_missing_or_few(
    lab: Lab, choices: Make, validation: int, warning: str | None, stops: bool
) -> None:
    body = choices(TINY_ID)
    body["stages"][0]["dataset_version_id"] = version_of(lab, 20, validation)
    warnings, chosen = run_file_of(lab, body)
    about = [text for text in warnings if "validation row" in text]
    assert [text.startswith(warning or "") for text in about] == ([True] if warning else [])
    assert chosen.early_stopping is stops, "the run file promises only what can happen"


def test_every_setting_of_the_checks_goes_into_the_run_file(lab: Lab, choices: Make) -> None:
    body = choices(TINY_ID)
    own = {"every_steps": 7, "early_stopping": False, "patience": 5, "min_change": 0.01}
    body["validation"] = own
    _, chosen = run_file_of(lab, body)
    assert chosen.model_dump() == own


def test_the_comparison_names_the_checkpoint_that_the_worker_kept() -> None:
    events = sample_events(Scenario.STOPPED_EARLY)
    [end] = [event for event in events if isinstance(event, StageEndEvent)]
    assert end.best_step is not None
    assert end.best_step < end.steps
    assert result_of("run", events, None).best_step == end.best_step

    # Without its last events, as while it still runs.
    checks = [event for event in events if isinstance(event, ValidationEvent)]
    found = kept_check(checks, 0)
    assert found is not None
    assert found.step == end.best_step

    # The worker found that checkpoint damaged, and used another one.
    other = checks[0].step
    damaged = end.model_copy(update={"best_step": other, "result_step": other})
    assert result_of("run", [*checks, damaged], None).best_step == other
    unknown = end.model_copy(update={"best_step": None})
    assert result_of("run", [*checks, unknown], None).best_step is None


@pytest.mark.parametrize(("best", "kept"), [(4, 4), (None, 6)])
def test_a_cancelled_run_gives_its_best_checkpoint_or_else_its_newest_one(
    tmp_path: Path, best: int | None, kept: int
) -> None:
    folder = RunFolder(tmp_path)
    with EventWriter(folder.events, clock=time.monotonic) as writer:
        for step in (2, 4, 6):
            path = f"checkpoints/stage-0/checkpoint-{step}"
            if step > 2:  # the oldest one is deleted again
                folder.resolve(path).mkdir(parents=True)
            writer.write(
                CheckpointEvent,
                stage=0,
                step=step,
                path=path,
                bytes=1,
                reason=CheckpointReason.SCHEDULE,
                best=step == best,
            )
    assert _result_folder(folder) == folder.checkpoints / "stage-0" / f"checkpoint-{kept}"
