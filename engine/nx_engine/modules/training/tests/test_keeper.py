"""A time limit ends the checkpoints of a run, and only those (ADM-10, #197)."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nx_engine.contracts.datasets import DatasetVersion, VersionNotFoundError
from nx_engine.contracts.registry import TOPIC_FILES_DELETED
from nx_engine.contracts.security import DataKind, Keeper, StillInUseError, StoredItem
from nx_engine.contracts.training import SCRIPT_WORK
from nx_engine.core import artifacts, db, events, host
from nx_engine.core.types import utc_now
from nx_engine.fakes.datasets import CHAT_VERSION_ID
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
    return CheckpointKeeper(service().folder, lambda: lab.security, lambda: lab.datasets)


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


def rows_of(version_id: str = CHAT_VERSION_ID) -> StoredItem:
    return StoredItem(
        kind=DataKind.DATASET, id=version_id, name="x", project_id=CLAIMS_PROJECT_ID,
        since=utc_now(),
    )  # fmt: skip


def test_the_copies_of_the_rows_go_with_their_dataset(
    lab: Lab, choices: Make, keeper: CheckpointKeeper
) -> None:
    run = ended(lab, choices)
    folder, item = service().folder(run["id"]), rows_of()
    assert list(folder.data.rglob("train.jsonl*")), "the worker read them here"
    assert keeper.left_of(item) == [
        f"The copy of its rows in the folder of the run “{run['name']}”, under data or script_work."
    ]
    # What a custom script wrote can hold rows too (#132).
    written = folder.path / SCRIPT_WORK / "rows-of-the-script.jsonl.locked"
    written.parent.mkdir()
    written.write_text("made up")
    keeper.delete(rows_of("another-version"))
    assert keeper.left_of(item)
    keeper.delete(item)
    assert not folder.data.exists() and not written.parent.exists()
    assert folder.adapter.is_dir() and folder.checkpoints.is_dir() and folder.run_file.is_file()
    assert keeper.left_of(item) == []
    keeper.delete(item)  # a second call after a stop
    assert lab.security.audit.actions().count("training.run_rows_deleted") == 1


def test_a_time_limit_takes_the_copies_after_the_dataset(
    lab: Lab, choices: Make, keeper: CheckpointKeeper, monkeypatch: pytest.MonkeyPatch
) -> None:
    ended(lab, choices)

    def copies(after: timedelta = LATER) -> list[StoredItem]:
        found = keeper.older_than(DataKind.DATASET, utc_now() + after, project_id=CLAIMS_PROJECT_ID)
        return list(found)

    assert copies() == [], "`datasets` decides about its versions"

    def gone(version_id: str) -> DatasetVersion:
        raise VersionNotFoundError("It was deleted.", next_step="Choose another one.")

    monkeypatch.setattr(lab.datasets, "get_version", gone)
    assert copies(after=-LATER) == []
    (item,) = copies()
    assert (item.id, item.kind) == (CHAT_VERSION_ID, DataKind.DATASET)
    keeper.delete(item)
    assert copies() == []


def test_a_run_that_can_go_on_needs_its_rows(
    lab: Lab, choices: Make, keeper: CheckpointKeeper
) -> None:
    run = paused(lab, choices)
    with pytest.raises(StillInUseError, match="paused"):
        keeper.delete(rows_of())
    assert service().folder(run["id"]).data.is_dir()
    keeper.delete(rows_of(), although_in_use=True)
    assert not service().folder(run["id"]).data.exists()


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
            {
                "version_id": "version-1",
                "run_id": run["id"],
                "digests": [f["digest"] for f in files],
            },
        )
    folder = service().folder(run["id"])
    digests = [file["digest"].removeprefix("sha256:") for file in files]
    until = time.monotonic() + 30
    # The files go last, after the note about them, and in the copy of the run folder last of all.
    while time.monotonic() < until and (
        any(map(artifacts.exists, digests)) or list(folder.adapter.rglob("*.safetensors*"))
    ):
        time.sleep(0.05)
    assert service().row(run["id"]).result_files == []
    for digest in digests:
        assert (RUN_FILES, run["id"]) not in [
            (u.object_type, u.object_id) for u in artifacts.users(digest)
        ]
        assert not artifacts.exists(digest), "nobody else used it"
    assert not list(folder.adapter.rglob("*.safetensors*"))
    assert folder.run_file.is_file() and folder.events.is_file(), "the run and its curves stay"
    assert lab.get(f"/runs/{run['id']}")["state"] == "succeeded"
    assert "training.result_files_deleted" in lab.security.audit.actions()


def test_on_a_team_server_the_result_lies_with_its_project(lab: Lab, choices: Make) -> None:
    """Each project has a folder and a key of its own for files there (NFR-4, #191)."""
    workspace = host.workspace()
    store = artifacts.FolderStore(workspace.folder / "files of the server")
    artifacts.open_store(store, workspace.temp / "incoming", is_separate=True)
    run = ended(lab, choices)
    files = service().row(run["id"]).result_files
    assert files
    places = {artifacts.read_name(name)[1] for name, _ in store.listed()}
    assert places == {CLAIMS_PROJECT_ID}
    for file in files:
        assert store.path(
            artifacts.name_of(file["digest"].removeprefix("sha256:"), CLAIMS_PROJECT_ID)
        ).is_file()
