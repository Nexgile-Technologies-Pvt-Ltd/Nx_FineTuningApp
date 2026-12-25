"""Remembers when each version was live, because the registry only says what is live now.

It listens to every change of a version. At the start of the engine it compares what it has with
the registry, so that nothing is missing after a crash.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.projects import Projects, ProjectsError
from nx_engine.contracts.registry import (
    Registry,
    RegistryError,
    Version,
    VersionStatus,
    trained_version,
)
from nx_engine.core import db
from nx_engine.core.events import Event
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now

from ..models import LiveTimeRow
from ..names import CostOwner
from .counting import LiveTime
from .month import Month

log = logging.getLogger(__name__)

LIVE = VersionStatus.LIVE.value


class LiveTimes:
    def __init__(self, projects: Projects, versions: Callable[[], Registry | None]) -> None:
        """``versions`` gives None when the registry is off or only played by a stand-in."""
        self._projects = projects
        self._versions = versions

    @property
    def known(self) -> bool:
        return self._versions() is not None

    def on_events(self, group: Sequence[Event]) -> None:
        for event in group:
            data = event.data
            try:
                at = datetime.fromisoformat(str(data["at"]))
                if data["after"] == LIVE and data["before"] != LIVE:
                    self._begin(str(data["version_id"]), at)
                elif data["before"] == LIVE and data["after"] != LIVE:
                    self._end(str(data["version_id"]), at)
            except Exception:
                log.exception("The live time of the version %s is not up to date", data)

    def catch_up(self) -> None:
        """Begin what is live and not known here, and end what is not live any more."""
        versions = self._versions()
        if versions is None:
            return
        live = {}
        for project in self._projects.list_projects(include_archived=True):
            for line in self._projects.list_lines(project.id, include_archived=True):
                if (version := versions.live(line.id)) is not None:
                    live[version.id] = version.status_changed_at
        with db.read_session() as session:
            open_now = set(
                session.scalars(
                    select(LiveTimeRow.version_id).where(LiveTimeRow.ended_at.is_(None))
                )
            )
        for version_id in sorted(open_now - set(live)):
            try:
                ended_at = versions.get(version_id).status_changed_at
            except RegistryError:  # it is gone, and nobody knows since when
                ended_at = utc_now()
            self._end(version_id, ended_at)
        for version_id in sorted(set(live) - open_now):
            self._begin(version_id, live[version_id])

    def end_line(self, line_id: str, at: datetime) -> None:
        """The line is deleted, and nothing of it runs any more. What it was stays."""
        with db.session() as session:
            session.execute(
                update(LiveTimeRow)
                .where(LiveTimeRow.line_id == line_id, LiveTimeRow.ended_at.is_(None))
                .values(ended_at=at)
            )

    def _begin(self, version_id: str, at: datetime) -> None:
        versions = self._versions()
        if versions is None:
            return
        version = versions.get(version_id)
        line = self._projects.get_line(version.line_id)
        try:
            project_name = self._projects.get(line.project_id).name
        except ProjectsError:
            project_name = line.project_id
        with db.session() as session:
            known = session.scalar(
                select(LiveTimeRow.id).where(
                    LiveTimeRow.version_id == version_id,
                    (LiveTimeRow.ended_at.is_(None)) | (LiveTimeRow.started_at == at),
                )
            )
            if known is not None:
                return
            session.add(
                LiveTimeRow(
                    id=new_id(),
                    line_id=line.id,
                    line_name=line.name,
                    project_id=line.project_id,
                    project_name=project_name,
                    version_id=version_id,
                    version_name=version.name,
                    run_id=_training_of(version, versions),
                    started_at=at,
                    ended_at=None,
                )
            )

    def _end(self, version_id: str, at: datetime) -> None:
        with db.session() as session:
            row = session.scalar(
                select(LiveTimeRow).where(
                    LiveTimeRow.version_id == version_id, LiveTimeRow.ended_at.is_(None)
                )
            )
            if row is not None:
                row.ended_at = max(at, row.started_at)


def _training_of(version: Version, versions: Registry) -> str:
    """The run that the costs of the training stand under. A build with fewer bits is a version of
    its own, and its training is the one of the version that it was made from."""
    try:
        return trained_version(version, versions.get).run_id
    except RegistryError:  # that version is gone. When this one went live still counts.
        return version.run_id


def read_live_times(session: Session, month: Month) -> list[LiveTime]:
    """What was live before the month ended, oldest first."""
    rows = session.scalars(
        select(LiveTimeRow)
        .where(LiveTimeRow.started_at < month.end)
        .order_by(LiveTimeRow.started_at, LiveTimeRow.id)
    )
    return [
        LiveTime(
            line=CostOwner(id=row.line_id, label=row.line_name),
            project=CostOwner(id=row.project_id, label=row.project_name),
            version=row.version_name,
            run_id=row.run_id,
            started_at=row.started_at,
            ended_at=row.ended_at,
        )
        for row in rows
    ]
