"""What ``sources`` keeps for a project, and what happens to it when the project goes."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import func, select

from nx_engine.contracts.projects import (
    LineAction,
    LineBlocker,
    LineHolding,
    LostItem,
    RowScope,
    RowStep,
    Stage,
    StageStatus,
)
from nx_engine.contracts.security import THE_APP
from nx_engine.modules.sources.connections import Connections
from nx_engine.modules.sources.forget import delete_project_data
from nx_engine.modules.sources.losses import STEP, lost_files, read_step
from nx_engine.modules.sources.models import DocumentRow, SourceRow, VersionRow
from nx_engine.modules.sources.ports import Ports
from nx_engine.modules.sources.previews import Previews
from nx_engine.modules.sources.stage import connect_status


class SourcesOfAProject:
    """The ``LineParticipant``, ``ProjectParticipant`` and ``StepParticipant`` of this module.

    Sources belong to the project, so there is nothing to stop or to delete for one line.
    """

    module = "sources"
    stages: Sequence[Stage] = ()
    """``Stage.CONNECT`` as soon as a test of `projects` allows it, see docs/decisions/E08.4.md."""

    def __init__(self, ports: Ports, previews: Previews, connections: Connections) -> None:
        self._ports = ports
        self._previews = previews
        self._connections = connections

    def stage_status(self, line_id: str, stage: Stage) -> StageStatus:
        return connect_status(self._ports, self._ports.projects().get_line(line_id).project_id)

    def blockers(self, line_id: str, action: LineAction) -> Sequence[LineBlocker]:
        return []

    def holdings(self, line_id: str) -> Sequence[LineHolding]:
        return []

    def delete_line(self, line_id: str) -> None:
        """Nothing here belongs to one line."""

    def project_blockers(self, project_id: str, action: LineAction) -> Sequence[LineBlocker]:
        """An archived project keeps what it has, but nothing may still come in."""
        return [
            LineBlocker(
                reason=f"A sync of “{source.name}” has not ended.",
                next_step="Wait until it has ended, or cancel it.",
                job_id=source.sync_job_id,
            )
            for source in self._sources(project_id)
            if source.sync_job_id and self._ports.jobs.state(source.sync_job_id)
        ]

    def project_holdings(self, project_id: str) -> Sequence[LineHolding]:
        sources = len([row for row in self._sources(project_id) if row.removed_at is None])
        mine = (DocumentRow.project_id == project_id) & DocumentRow.is_archive.is_(False)
        with self._ports.read_session() as session:
            documents = session.scalar(select(func.count()).select_from(DocumentRow).where(mine))
            versions = session.scalar(
                select(func.count())
                .select_from(VersionRow)
                .join(DocumentRow, DocumentRow.id == VersionRow.document_id)
                .where(mine)
            )
        found = [
            LineHolding(kind="connected sources", count=sources),
            LineHolding(kind="documents", count=documents or 0),
            LineHolding(kind="stored versions of documents", count=versions or 0),
        ]
        return [holding for holding in found if holding.count]

    def delete_project(self, project_id: str) -> None:
        """Deletes only what the app stored. The files at each source stay."""
        sources = self._sources(project_id)
        for source in sources:
            if source.sync_job_id:
                self._ports.jobs.cancel(source.sync_job_id)
            self._previews.forget(source.id)
            self._connections.delete_secrets(source)
        delete_project_data(self._ports, project_id)
        if sources:
            self._ports.security.audit.record(
                "sources.project_data_deleted",
                "project",
                project_id,
                {"source_count": len(sources)},
                project_id=project_id,
                actor=THE_APP,
            )

    def row_steps(self, scope: RowScope) -> Sequence[RowStep]:
        step = read_step(self._ports, scope)
        return [step] if step else []

    def lost_items(
        self, scope: RowScope, step_id: str, loss_id: str, *, after: str | None, limit: int
    ) -> Sequence[LostItem]:
        if step_id != STEP:
            return []
        return lost_files(self._ports, scope, loss_id, after=after, limit=limit)

    def _sources(self, project_id: str) -> list[SourceRow]:
        with self._ports.read_session() as session:
            return list(
                session.scalars(select(SourceRow).where(SourceRow.project_id == project_id))
            )
