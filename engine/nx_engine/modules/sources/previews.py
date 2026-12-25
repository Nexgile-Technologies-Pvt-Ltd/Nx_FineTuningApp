"""Runs the look at a source and keeps the last one of each source."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict
from enum import StrEnum
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.sources import SourcesError
from nx_engine.core.ids import new_id
from nx_engine.modules.sources.connections import Connections
from nx_engine.modules.sources.connectors.base import ConnectionProblemError, match_key
from nx_engine.modules.sources.forgotten import Forgotten
from nx_engine.modules.sources.models import PreviewRow, SourceRow
from nx_engine.modules.sources.ports import ARTIFACT_LISTING, JOB_PREVIEW, USE_PREVIEW, Ports
from nx_engine.modules.sources.preview import Look, Scope, look, measure, read_listing
from nx_engine.modules.sources.rules import Rules
from nx_engine.modules.sources.sync import Progress


class PreviewState(StrEnum):
    RUNNING = "running"
    FINISHED = "finished"
    FAILED = "failed"
    CANCELLED = "cancelled"


class NoPreviewError(SourcesError):
    code = "sources.no_preview"
    status = 409


class Previews:
    def __init__(self, ports: Ports, connections: Connections, max_bytes: int) -> None:
        self._ports = ports
        self._connections = connections
        self._max_bytes = max_bytes

    def start(self, source: SourceRow) -> PreviewRow:
        """Looks at the source in the background. Finds the look that is still running."""
        earlier = self.get(source.id)
        if earlier is not None and earlier.state == PreviewState.RUNNING:
            return earlier
        self.forget(source.id)
        id_ = new_id()
        job_id = self._ports.jobs.submit(
            JOB_PREVIEW,
            {"source_id": source.id, "preview_id": id_},
            source.project_id,
            title=f"Look at “{source.name}”",
            screen_path=f"/sources/connections/{source.id}/scope?project={source.project_id}",
        )
        row = PreviewRow(
            id=id_,
            source_id=source.id,
            job_id=job_id,
            state=PreviewState.RUNNING,
            started_at=self._ports.now(),
            found=0,
            sample={},
            reasons={},
        )
        with self._ports.session() as session:
            session.add(row)
        return row

    def run(
        self,
        source: SourceRow,
        preview_id: str,
        *,
        progress: Callable[[Progress], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> PreviewRow | None:
        """The work of the job. ``None`` when the source changed and nobody waits for it."""

        def show(found: int) -> None:
            if progress is not None:
                progress(Progress(found, None))
            self._change(preview_id, found=found)

        with self._ports.read_session() as session:
            forgotten = Forgotten(session, source.project_id, source.id)
        connector = self._connections.open(source, should_stop=should_stop, found=show)
        try:
            seen = look(
                connector,
                Rules.from_dict(source.rules),
                max_bytes=self._max_bytes,
                progress=show,
                should_stop=should_stop or (lambda: False),
                leaves_out=lambda item: forgotten.at(item.id, match_key(item.path)),
            )
        except ConnectionProblemError as error:
            return self._change(
                preview_id,
                state=PreviewState.FAILED,
                finished_at=self._ports.now(),
                error=error.detail,
                error_next_step=error.next_step,
            )
        finally:
            connector.close()
        if seen is None:
            return self._change(
                preview_id, state=PreviewState.CANCELLED, finished_at=self._ports.now()
            )
        with seen.listing:
            return self._keep(source, preview_id, seen)

    def get(self, source_id: str) -> PreviewRow | None:
        with self._ports.read_session() as session:
            row = _row_of(session, source_id)
        if (
            row is not None
            and row.state == PreviewState.RUNNING
            and row.job_id is not None
            and self._ports.jobs.state(row.job_id) is None
        ):
            # The job was ended before its work could say so. This row is only a copy.
            row.state = PreviewState.CANCELLED
        return row

    def count(self, source_id: str, rules: Rules) -> Scope:
        """What these rules let in, counted from the kept list, without asking the source."""
        row = self.get(source_id)
        if row is None or row.listing_digest is None:
            raise NoPreviewError(
                "The app has not looked at this source yet.", "Look at the source first."
            )
        with self._ports.artifacts.open(row.listing_digest) as file:
            return measure(read_listing(file), row.sample, rules)

    def forget(self, source_id: str) -> None:
        """The list is of no use any more, for example because the source is another place."""
        with self._ports.session() as session:
            row = _row_of(session, source_id)
            if row is None:
                return
            session.delete(row)
            self._ports.artifacts.release(USE_PREVIEW, source_id)
        if row.listing_digest is not None:
            self._ports.artifacts.delete_unused(row.listing_digest)

    # Inside

    def _keep(self, source: SourceRow, preview_id: str, seen: Look) -> PreviewRow | None:
        digest = self._ports.artifacts.put(seen.listing, ARTIFACT_LISTING)
        row = self._change(
            preview_id,
            state=PreviewState.FINISHED,
            finished_at=self._ports.now(),
            found=seen.found,
            listing_digest=digest,
            sample=dict(seen.sample),
            reasons=_words(seen),
        )
        if row is not None:
            self._ports.artifacts.use(
                digest, USE_PREVIEW, source.id, label=f"The list of files of “{source.name}”"
            )
        return row

    def _change(self, preview_id: str, **values: Any) -> PreviewRow | None:
        with self._ports.session() as session:
            row = session.get(PreviewRow, preview_id)
            if row is None:
                return None
            for name, value in values.items():
                setattr(row, name, value)
        return row


def _row_of(session: Session, source_id: str) -> PreviewRow | None:
    return session.scalars(select(PreviewRow).where(PreviewRow.source_id == source_id)).first()


def _words(seen: Look) -> dict[str, Mapping[str, str]]:
    return {code: asdict(problem) for code, problem in seen.reasons.items()}
