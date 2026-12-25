"""Lets a time limit end the checkpoints of training runs (ADM-10). `security` has the rules, the
legal holds and the certificate, see `Keeper` in its contract.

A checkpoint is what a run keeps to go on from: the folder `checkpoints/` of its run folder. The
result of the run (its adapter, the files that the registry takes), its run file, its events and its
record stay. The time of the checkpoints begins when the run ended, so a run that is still queued,
running or paused has none.

When a dataset version is deleted, the copies of its rows go from the run folders too: `data/`, which
the worker read, and `script_work/` of a custom script. A run cannot go on without its dataset
anyway, see `prepare.check_dataset`.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime
from pathlib import Path

import sqlalchemy as sa

from nx_engine.contracts.datasets import Datasets, VersionNotFoundError
from nx_engine.contracts.security import (
    THE_APP,
    AuditResult,
    DataKind,
    Security,
    StillInUseError,
    StoredItem,
)
from nx_engine.contracts.training import SCRIPT_WORK, RunFolder, RunState, load_run_file
from nx_engine.core import db

from .models import RunRow

ENDED = (RunState.SUCCEEDED, RunState.FAILED, RunState.CANCELLED)
_AT_ONCE = 100


class CheckpointKeeper:
    module = "training"
    kinds: Sequence[DataKind] = (DataKind.CHECKPOINT, DataKind.DATASET)

    def __init__(
        self,
        folder: Callable[[str], RunFolder],
        security: Callable[[], Security],
        datasets: Callable[[], Datasets],
    ) -> None:
        self._folder = folder
        self._security = security
        self._datasets = datasets

    def older_than(
        self, kind: DataKind, moment: datetime, *, project_id: str | None
    ) -> Iterator[StoredItem]:
        if project_id is None:
            return  # every run belongs to a project
        if kind is DataKind.DATASET:
            yield from self._rows_left_over(moment, project_id)
            return
        for row in _ended(project_id, RunRow.ended_at < moment):
            if _files(self._folder(row.id).checkpoints):
                yield _item(kind, row)

    def _rows_left_over(self, moment: datetime, project_id: str) -> Iterator[StoredItem]:
        """`datasets` says which datasets are due, and deletes them. The copies in the run folders
        go after that, because a run that failed can go on as long as its dataset is there."""
        seen = set[str]()
        for row in _ended(project_id, RunRow.created_at < moment):
            if not _rows_of(self._folder(row.id)):
                continue
            for stage in load_run_file(row.run_file).stages:
                version_id = stage.dataset.version_id
                if version_id not in seen and self._is_gone(version_id):
                    yield StoredItem(
                        kind=DataKind.DATASET,
                        id=version_id,
                        name=f"The copy of its rows for the run “{row.name}”",
                        project_id=project_id,
                        since=row.created_at,
                    )
                seen.add(version_id)

    def _is_gone(self, dataset_version_id: str) -> bool:
        try:
            self._datasets().get_version(dataset_version_id)
        except VersionNotFoundError:
            return True
        return False

    def delete(self, item: StoredItem, *, although_in_use: bool = False) -> None:
        if item.kind is DataKind.DATASET:
            self._delete_rows(item, although_in_use)
            return
        with db.read_session() as session:
            row = session.get(RunRow, item.id)
            forks = session.scalars(
                sa.select(RunRow).where(
                    RunRow.parent_run_id == item.id, RunRow.start_with.is_not(None)
                )
            ).all()
        if row is None:
            return
        if row.state in (RunState.QUEUED, RunState.RUNNING):
            # The worker writes there now. Not even a person can decide this away.
            raise StillInUseError(
                f"The run “{row.name}” is {row.state} and writes its checkpoints now. "
                "Cancel it first, or wait for its end."
            )
        if not although_in_use:
            if row.state == RunState.PAUSED:
                raise StillInUseError(
                    f"The run “{row.name}” is paused, and goes on from its last checkpoint."
                )
            if waiting := [fork for fork in forks if fork.state == RunState.QUEUED]:
                names = ", ".join(f"“{fork.name}”" for fork in waiting)
                raise StillInUseError(
                    f"The run {names} has not begun yet, and is to go on from a checkpoint of "
                    f"the run “{row.name}”."
                )
        checkpoints = self._folder(row.id).checkpoints
        count = len(_files(checkpoints))
        shutil.rmtree(checkpoints, ignore_errors=True)
        self._security().audit.record(
            "training.checkpoints_deleted",
            "run",
            row.id,
            {"files": count, "although_in_use": although_in_use},
            result=AuditResult.SUCCEEDED,
            project_id=row.project_id,
            actor=THE_APP,
        )

    def left_of(self, item: StoredItem) -> Sequence[str]:
        """What is still in the run folder, and the copies that forks took to go on from."""
        if item.kind is DataKind.DATASET:
            return [
                f"The copy of its rows in the folder of the run “{run.name}”, under data or "
                f"{SCRIPT_WORK}."
                for run in self._runs_on(item.id)
                if _rows_of(self._folder(run.id))
            ]
        with db.read_session() as session:
            row = session.get(RunRow, item.id)
            forks = session.scalars(sa.select(RunRow).where(RunRow.parent_run_id == item.id)).all()
        if row is None:
            return ()
        left = []
        if files := _files(self._folder(row.id).checkpoints):
            left.append(
                f"{len(files)} files in the folder of the run “{row.name}”, under checkpoints."
            )
        left += [
            f"The run “{fork.name}” went on from a copy of one of them, and keeps its own "
            "checkpoints, with their own time limit."
            for fork in forks
            if _files(self._folder(fork.id).checkpoints)
        ]
        return left

    def _delete_rows(self, item: StoredItem, although_in_use: bool) -> None:
        runs = [run for run in self._runs_on(item.id) if _rows_of(self._folder(run.id))]
        for run in runs:
            if run.state in (RunState.QUEUED, RunState.RUNNING):
                raise StillInUseError(
                    f"The run “{run.name}” is {run.state} and learns from these rows now. "
                    "Cancel it first, or wait for its end."
                )
            if run.state == RunState.PAUSED and not although_in_use:
                raise StillInUseError(
                    f"The run “{run.name}” is paused, and needs these rows to go on."
                )
        for run in runs:
            parts = _parts_with_rows(self._folder(run.id))
            count = sum(len(_files(part)) for part in parts)
            for part in parts:
                shutil.rmtree(part, ignore_errors=True)
            self._security().audit.record(
                "training.run_rows_deleted",
                "run",
                run.id,
                {
                    "files": count,
                    "dataset_version_id": item.id,
                    "although_in_use": although_in_use,
                },
                result=AuditResult.SUCCEEDED,
                project_id=run.project_id,
                actor=THE_APP,
            )

    @staticmethod
    def _runs_on(dataset_version_id: str) -> Sequence[RunRow]:
        """Trials of a search too. The run file names each dataset version that a run learns from."""
        wanted = sa.select(RunRow).where(RunRow.run_file.contains(dataset_version_id))
        with db.read_session() as session:
            return session.scalars(wanted.order_by(RunRow.id)).all()


def _ended(project_id: str, *where: sa.ColumnElement[bool]) -> Iterator[RunRow]:
    """The runs of the project that have ended, page by page."""
    after = ""
    while True:
        with db.read_session() as session:
            found = session.scalars(
                sa.select(RunRow)
                .where(
                    RunRow.project_id == project_id,
                    RunRow.id > after,
                    RunRow.state.in_([state.value for state in ENDED]),
                    *where,
                )
                .order_by(RunRow.id)
                .limit(_AT_ONCE)
            ).all()
        yield from found
        if len(found) < _AT_ONCE:
            return
        after = found[-1].id


def _item(kind: DataKind, row: RunRow) -> StoredItem:
    return StoredItem(
        kind=kind,
        id=row.id,
        name=f"Checkpoints of the run “{row.name}”",
        project_id=row.project_id,
        since=row.ended_at or row.created_at,  # only runs that ended are asked for
    )


def _parts_with_rows(folder: RunFolder) -> tuple[Path, ...]:
    """`data/`, which the worker read, and `script_work/`, where a custom script may have
    written rows of its own or checkpoints made from them (#132)."""
    return (folder.data, folder.path / SCRIPT_WORK)


def _rows_of(folder: RunFolder) -> list[Path]:
    return [path for part in _parts_with_rows(folder) for path in _files(part)]


def _files(folder: Path) -> list[Path]:
    return [path for path in folder.rglob("*") if path.is_file()] if folder.is_dir() else []
