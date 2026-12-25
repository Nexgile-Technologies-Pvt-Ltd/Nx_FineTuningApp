"""What `training` says about a model line: how its training stands, what stops an archive or a
delete, and what is kept for it."""

from __future__ import annotations

import logging
import shutil
from collections.abc import Callable, Sequence

import sqlalchemy as sa

from nx_engine.contracts.projects import (
    ActiveRun,
    LineAction,
    LineBlocker,
    LineHolding,
    Stage,
    StageState,
    StageStatus,
)
from nx_engine.contracts.training import RunFolder, RunState
from nx_engine.core import artifacts, db

from .models import LaunchRow, RunRow, SearchRow

log = logging.getLogger(__name__)

RUN_FILES = "training.run"
"""Who uses the files of a result in `core.artifacts`."""
ACTIVE = (RunState.QUEUED, RunState.RUNNING, RunState.PAUSED)


class TrainingOfALine:
    """The `LineParticipant` of this module."""

    module = "training"
    stages = (Stage.TRAIN,)

    def __init__(
        self, rows: Callable[[str], Sequence[RunRow]], folder: Callable[[str], RunFolder]
    ) -> None:
        self._rows = rows
        """The runs of a line, newest first, each in its present state."""
        self._folder = folder

    def stage_status(self, line_id: str, stage: Stage) -> StageStatus:
        # A trial of a search is work, but no result.
        rows = [
            row
            for row in self._rows(line_id)
            if row.search_id is None or RunState(row.state) in ACTIVE
        ]

        def status(state: StageState, reason: str, next_step: str | None = None) -> StageStatus:
            return StageStatus(
                stage=stage,
                state=state,
                reason=reason,
                next_step=next_step,
                screen_path=f"/training?line={line_id}",
                changed_at=done[0].ended_at if done else None,
                active_runs=[
                    ActiveRun(run_id=row.id, name=row.name, started_at=row.started_at)
                    for row in active
                ],
            )

        active = [row for row in rows if RunState(row.state) in ACTIVE]
        done = [row for row in rows if row.state == RunState.SUCCEEDED]
        going = [row for row in active if row.state != RunState.PAUSED]
        if going:
            return status(StageState.RUNNING, f"{_runs(len(going))} training or waiting.")
        if active:
            return status(
                StageState.NEEDS_ATTENTION,
                f"{_runs(len(active))} paused.",
                "Resume or cancel the paused training.",
            )
        if not rows:
            return status(
                StageState.NOT_STARTED,
                "Nothing was trained yet.",
                "Choose base models and a frozen dataset version.",
            )
        newest = rows[0]
        if newest.state == RunState.FAILED and not done:
            return status(
                StageState.FAILED, newest.reason or "The last training failed.", newest.next_step
            )
        if done:
            return status(StageState.DONE, f"{_runs(len(done))} finished.")
        return status(
            StageState.NOT_STARTED, "All training was cancelled.", "Start a new training."
        )

    def blockers(self, line_id: str, action: LineAction) -> Sequence[LineBlocker]:
        return [
            LineBlocker(
                reason=f"“{row.name}” is still {_WORDS[RunState(row.state)]}.",
                next_step="Wait until it has ended, or cancel it.",
                job_id=row.id,
            )
            for row in self._rows(line_id)
            if RunState(row.state) in ACTIVE
        ]

    def holdings(self, line_id: str) -> Sequence[LineHolding]:
        count = len(self._rows(line_id))
        return [LineHolding(kind="training runs", count=count)] if count else []

    def delete_line(self, line_id: str) -> None:
        """The runs with their folders. The entries in the activity log stay."""
        run_ids = [row.id for row in self._rows(line_id)]
        with db.session() as session:
            session.execute(sa.delete(RunRow).where(RunRow.line_id == line_id))
            session.execute(sa.delete(LaunchRow).where(LaunchRow.line_id == line_id))
            session.execute(sa.delete(SearchRow).where(SearchRow.line_id == line_id))
            for run_id in run_ids:
                artifacts.release(RUN_FILES, run_id)
        for run_id in run_ids:
            path = self._folder(run_id).path
            shutil.rmtree(path, ignore_errors=True)
            if path.exists():
                log.warning("the folder of run %s could not be deleted completely", run_id)


_WORDS = {
    RunState.QUEUED: "waiting for its turn",
    RunState.RUNNING: "training",
    RunState.PAUSED: "paused",
}


def _runs(count: int) -> str:
    return "1 run is" if count == 1 else f"{count} runs are"
