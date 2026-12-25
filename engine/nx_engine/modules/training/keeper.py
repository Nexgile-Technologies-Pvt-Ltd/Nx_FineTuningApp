"""Lets a time limit end the checkpoints of training runs (ADM-10). `security` has the rules, the
legal holds and the certificate, see `Keeper` in its contract.

A checkpoint is what a run keeps to go on from: the folder `checkpoints/` of its run folder. The
result of the run (its adapter, the files that the registry takes), its run file, its events and its
record stay. The time of the checkpoints begins when the run ended, so a run that is still queued,
running or paused has none.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime
from pathlib import Path

import sqlalchemy as sa

from nx_engine.contracts.security import (
    THE_APP,
    AuditResult,
    DataKind,
    Security,
    StillInUseError,
    StoredItem,
)
from nx_engine.contracts.training import RunFolder, RunState
from nx_engine.core import db

from .models import RunRow

ENDED = (RunState.SUCCEEDED, RunState.FAILED, RunState.CANCELLED)
_AT_ONCE = 100


class CheckpointKeeper:
    module = "training"
    kinds: Sequence[DataKind] = (DataKind.CHECKPOINT,)

    def __init__(
        self, folder: Callable[[str], RunFolder], security: Callable[[], Security]
    ) -> None:
        self._folder = folder
        self._security = security

    def older_than(
        self, kind: DataKind, moment: datetime, *, project_id: str | None
    ) -> Iterator[StoredItem]:
        if project_id is None:
            return  # every run belongs to a project
        after = ""
        while True:
            with db.read_session() as session:
                found = session.scalars(
                    sa.select(RunRow)
                    .where(
                        RunRow.project_id == project_id,
                        RunRow.id > after,
                        RunRow.state.in_([state.value for state in ENDED]),
                        RunRow.ended_at < moment,
                    )
                    .order_by(RunRow.id)
                    .limit(_AT_ONCE)
                ).all()
            for row in found:
                if _files(self._folder(row.id).checkpoints):
                    yield _item(kind, row)
            if len(found) < _AT_ONCE:
                return
            after = found[-1].id

    def delete(self, item: StoredItem, *, although_in_use: bool = False) -> None:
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


def _item(kind: DataKind, row: RunRow) -> StoredItem:
    return StoredItem(
        kind=kind,
        id=row.id,
        name=f"Checkpoints of the run “{row.name}”",
        project_id=row.project_id,
        since=row.ended_at or row.created_at,  # only runs that ended are asked for
    )


def _files(folder: Path) -> list[Path]:
    return [path for path in folder.rglob("*") if path.is_file()] if folder.is_dir() else []
