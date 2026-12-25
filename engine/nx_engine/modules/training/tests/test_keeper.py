"""A time limit ends the checkpoints of a run, and only those (ADM-10, #197)."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nx_engine.contracts.registry import TOPIC_FILES_DELETED
from nx_engine.contracts.security import DataKind, Keeper, StillInUseError, StoredItem
from nx_engine.core import artifacts, db, events
from nx_engine.core.types import utc_now
from nx_engine.fakes.projects import CLAIMS_PROJECT_ID

from ..keeper import CheckpointKeeper
from ..line import RUN_FILES
from ..models import RunRow
from ..service import service
from .conftest import Lab
from .test_steer import begin, paused

Make = Callable[..., dict[str, Any]]
LATER = timedelta(days=1)


@pytest.fixture
def keeper(lab: Lab) -> CheckpointKeeper:
    return CheckpointKeeper(service().folder, lambda: lab.security)


def due(keeper: CheckpointKeeper, *, after: timedelta = LATER) -> list[StoredItem]:
    moment = utc_now() + after
    return list(keeper.older_than(DataKind.CHECKPOINT, moment, project_id=CLAIMS_PROJECT_ID))


def ended(lab: Lab, choices: Make) -> dict[str, Any]:
    run = lab.wait(begin(lab, choices)["id"])
    assert run["state"] == "succeeded"
    return run


def test_the_checkpoints_go_and_the_result_stays(
    lab: Lab, choices: Make, keeper: CheckpointKeeper
) -> None:
    assert isinstance(keeper, Keeper)
    run = ended(lab, choices)
    folder = service().folder(run["id"])
    assert folder.checkpoints.is_dir()
    assert due(keeper, after=-LATER) == [], "its time began when it ended"
    (item,) = due(keeper)
    assert (item.id, item.kind, item.project_id) == (
        run["id"],
        DataKind.CHECKPOINT,
        CLAIMS_PROJECT_ID,
    )
    assert run["name"] in item.name
    keeper.delete(item)
    assert not folder.checkpoints.exists()
    assert folder.adapter.is_dir() and folder.events.is_file() and folder.run_file.is_file()
    assert service().result_files(run["id"]), "the registry still takes the result"
    assert keeper.left_of(item) == []
    assert due(keeper) == [], "deleted ones are not asked for again"
    keeper.delete(item)  # a second call after a stop goes on, and finds nothing to do
    assert "training.checkpoints_deleted" in lab.security.audit.actions()


def test_a_paused_run_is_not_due_and_needs_a_person(
    lab: Lab, choices: Make, keeper: CheckpointKeeper
) -> None:
    run = paused(lab, choices)
    assert due(keeper) == []
    item = StoredItem(
        kind=DataKind.CHECKPOINT, id=run["id"], name="x", project_id=CLAIMS_PROJECT_ID,
        since=utc_now(),
    )  # fmt: skip
    with pytest.raises(StillInUseError, match="paused"):
        keeper.delete(item)
    assert service().folder(run["id"]).checkpoints.is_dir()
    keeper.delete(item, although_in_use=True)
    assert not service().folder(run["id"]).checkpoints.exists()


def test_a_running_run_keeps_them_whoever_asks(
    lab: Lab, choices: Make, keeper: CheckpointKeeper
) -> None:
    lab.compute.speed = 1.0  # it does not end by itself during the test
    run = begin(lab, choices)
    item = StoredItem(
        kind=DataKind.CHECKPOINT, id=run["id"], name="x", project_id=CLAIMS_PROJECT_ID,
        since=utc_now(),
    )  # fmt: skip
    with pytest.raises(StillInUseError, match="Cancel it first"):
        keeper.delete(item, although_in_use=True)
    lab.post(f"/runs/{run['id']}/cancel")
    lab.wait(run["id"])


def test_a_fork_that_has_not_begun_needs_them(
    lab: Lab, choices: Make, keeper: CheckpointKeeper
) -> None:
    parent, fork = ended(lab, choices), ended(lab, choices)
    with db.session() as session:  # as a fork is between its launch and its start
        session.execute(
            sa.update(RunRow)
            .where(RunRow.id == fork["id"])
            .values(parent_run_id=parent["id"], start_with={}, state="queued")
        )
    (item,) = due(keeper)
    assert item.id == parent["id"], "the fork has not ended"
    with pytest.raises(StillInUseError, match=fork["name"]):
        keeper.delete(item)
    keeper.delete(item, although_in_use=True)
    assert keeper.left_of(item) == [
        f"The run “{fork['name']}” went on from a copy of one of them, and keeps its own "
        "checkpoints, with their own time limit."
    ]


def test_the_run_lets_go_of_the_files_that_the_registry_deleted(lab: Lab, choices: Make) -> None:
    """#197 and #170: the registry deleted the files of the version that the run made."""
    run = ended(lab, choices)
    files = service().row(run["id"]).result_files
    weights = [file for file in files if file["name"].endswith(".safetensors")]
    assert weights
    with db.session():  # as the registry publishes it, after its own change
        events.publish(
            TOPIC_FILES_DELETED,
            {"id": "version-1", "run_id": run["id"], "digests": [f["digest"] for f in files]},
        )
    until = time.monotonic() + 10
    while service().row(run["id"]).result_files and time.monotonic() < until:
        time.sleep(0.05)
    assert service().row(run["id"]).result_files == []
    for file in files:
        digest = file["digest"].removeprefix("sha256:")
        assert (RUN_FILES, run["id"]) not in [
            (u.object_type, u.object_id) for u in artifacts.users(digest)
        ]
        assert not artifacts.exists(digest), "nobody else used it"
    folder = service().folder(run["id"])
    assert not list(folder.adapter.rglob("*.safetensors*"))
    assert folder.run_file.is_file() and folder.events.is_file(), "the run and its curves stay"
    assert lab.get(f"/runs/{run['id']}")["state"] == "succeeded"
    assert "training.result_files_deleted" in lab.security.audit.actions()
