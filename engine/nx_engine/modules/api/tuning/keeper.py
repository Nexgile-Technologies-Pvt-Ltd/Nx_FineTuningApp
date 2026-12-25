"""Lets tuning jobs go on while no script asks for them, and says what belongs to a project or a model line."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from functools import partial
from typing import Final

import sqlalchemy as sa

from nx_engine.contracts.projects import (
    LineAction,
    LineBlocker,
    LineHolding,
    Stage,
    StageStatus,
)
from nx_engine.contracts.registry import TOPIC_GATE_DECIDED
from nx_engine.contracts.training import RUN_FINISHED
from nx_engine.core import artifacts, db, events

from ..models import TuningFileRow, TuningJobRow, TuningLineRow
from . import files, jobs
from .jobs import Ask

log = logging.getLogger(__name__)

LOOK_EVERY: Final = 5.0
"""(proposed) Seconds. Nothing is asked while no job is open."""


class Keeper:
    module = "api"
    stages: Sequence[Stage] = ()

    def __init__(self) -> None:
        self._wake = threading.Event()
        self._closed = threading.Event()
        self._thread: threading.Thread | None = None
        self._ends: list[Callable[[], None]] = []

    # --- the desktop app ---

    def start(self, ask: Ask) -> None:
        """`ask` calls the app as its only user. On a team server nobody could say who that is."""
        self._closed.clear()
        self._ends = [
            events.subscribe([TOPIC_GATE_DECIDED, RUN_FINISHED], lambda _group: self._wake.set())
        ]
        self._thread = threading.Thread(target=self._work, args=(ask,), name="tuning", daemon=True)
        self._thread.start()

    def close(self) -> None:
        for end in self._ends:
            end()
        self._ends = []
        self._closed.set()
        self._wake.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(5.0)
        self._thread = None

    def _work(self, ask: Ask) -> None:
        while not self._closed.is_set():
            self._wake.clear()
            for job_id in self._tried(jobs.open_ids) or ():
                # One job with a fault does not hold up the others.
                self._tried(partial(jobs.advance, job_id, ask))
            self._wake.wait(LOOK_EVERY)

    def _tried[T](self, work: Callable[[], T]) -> T | None:
        if self._closed.is_set():
            return None
        try:
            return work()
        except Exception:
            if not self._closed.is_set():  # otherwise the workspace is closing
                log.exception("A tuning job could not go on. The app tries again.")
            return None

    # --- what `projects` asks before it deletes something ---

    def stage_status(self, line_id: str, stage: Stage) -> StageStatus:
        raise LookupError(f"{stage} of {line_id} belongs to another module")

    def blockers(self, line_id: str, action: LineAction) -> Sequence[LineBlocker]:
        return ()  # a run that trains is named by `training`

    def holdings(self, line_id: str) -> Sequence[LineHolding]:
        return _count(TuningFileRow.line_id == line_id, TuningJobRow.line_id == line_id)

    def delete_line(self, line_id: str) -> None:
        for row in _files(TuningFileRow.line_id == line_id):
            artifacts.release(files.USER, row)
        with db.session() as session:
            for table in (TuningJobRow, TuningFileRow, TuningLineRow):
                session.execute(sa.delete(table).where(table.line_id == line_id))

    def project_blockers(self, _project_id: str, _action: LineAction) -> Sequence[LineBlocker]:
        return ()

    def project_holdings(self, project_id: str) -> Sequence[LineHolding]:
        return ()  # each of them belongs to a line

    def delete_project(self, project_id: str) -> None:
        for row in _files(TuningFileRow.project_id == project_id):
            artifacts.release(files.USER, row)
        with db.session() as session:
            for table in (TuningJobRow, TuningFileRow, TuningLineRow):
                session.execute(sa.delete(table).where(table.project_id == project_id))


def _files(which: sa.ColumnElement[bool]) -> Sequence[str]:
    with db.read_session() as session:
        return session.scalars(sa.select(TuningFileRow.id).where(which)).all()


def _count(
    of_files: sa.ColumnElement[bool], of_jobs: sa.ColumnElement[bool]
) -> Sequence[LineHolding]:
    with db.read_session() as session:
        counts = {
            "files for tuning jobs": session.scalar(
                sa.select(sa.func.count()).select_from(TuningFileRow).where(of_files)
            ),
            "tuning jobs of scripts": session.scalar(
                sa.select(sa.func.count()).select_from(TuningJobRow).where(of_jobs)
            ),
        }
    return [LineHolding(kind=kind, count=count) for kind, count in counts.items() if count]
