"""What ``sources`` keeps for a project, and what happens to it when the project goes."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import func, select

from nx_engine.contracts.projects import LineAction, LineBlocker, LineHolding
from nx_engine.contracts.security import THE_APP
from nx_engine.modules.sources.connect import find_kind, secret_name
from nx_engine.modules.sources.forget import delete_project_data
from nx_engine.modules.sources.models import DocumentRow, SourceRow, VersionRow
from nx_engine.modules.sources.ports import Ports
from nx_engine.modules.sources.previews import Previews


class SourcesOfAProject:
    """The ``ProjectParticipant`` of this module."""

    module = "sources"

    def __init__(self, ports: Ports, previews: Previews) -> None:
        self._ports = ports
        self._previews = previews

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
            for field in find_kind(source.kind).secrets:
                self._ports.security.secrets.delete(secret_name(source.id, field))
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

    def _sources(self, project_id: str) -> list[SourceRow]:
        with self._ports.read_session() as session:
            return list(
                session.scalars(select(SourceRow).where(SourceRow.project_id == project_id))
            )
