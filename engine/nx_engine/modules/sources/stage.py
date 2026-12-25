"""How far the stage "Connect" of a model line is. Every line of a project has the same sources."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func, select

from nx_engine.contracts.projects import ActiveRun, Stage, StageState, StageStatus
from nx_engine.contracts.sources import DocumentState
from nx_engine.modules.sources.models import DocumentRow, SourceRow, SyncRow
from nx_engine.modules.sources.ports import Ports
from nx_engine.modules.sources.sync import SyncState

_RESULT = (DocumentState.READY, DocumentState.EXCLUDED, DocumentState.DELETED)
"""When a document gets one of these, the stages after this one have something to do."""


def connect_status(ports: Ports, project_id: str) -> StageStatus:
    """Counts in the database only, because a screen asks each time that it is shown."""
    of_project = (DocumentRow.project_id == project_id) & DocumentRow.is_archive.is_(False)
    newest = (select(func.max(SyncRow.id)).where(SyncRow.project_id == project_id)).group_by(
        SyncRow.source_id
    )
    with ports.read_session() as session:
        sources = {
            row.id: row
            for row in session.scalars(
                select(SourceRow)
                .where(SourceRow.project_id == project_id, SourceRow.removed_at.is_(None))
                .order_by(SourceRow.id)
            )
        }
        syncs = session.scalars(select(SyncRow).where(SyncRow.id.in_(newest))).all()
        counts: Counter[str] = Counter()
        changed_at: datetime | None = None
        for state, count, last in session.execute(
            select(DocumentRow.state, func.count(), func.max(DocumentRow.changed_at))
            .where(of_project)
            .group_by(DocumentRow.state)
        ):
            counts[state] = count
            if state in _RESULT:
                changed_at = max(changed_at or last, last)
    running = [
        ActiveRun(run_id=it.sync_job_id, name=f"Sync of “{it.name}”", job_id=it.sync_job_id)
        for it in sources.values()
        if it.sync_job_id is not None and ports.jobs.state(it.sync_job_id)
    ]
    state, reason, next_step, path = _where_it_stands(sources, syncs, counts, running)
    return StageStatus(
        stage=Stage.CONNECT,
        state=state,
        reason=reason,
        next_step=next_step,
        screen_path=f"{path}{'&' if '?' in path else '?'}project={project_id}",
        changed_at=changed_at,
        active_runs=running,
    )


def _where_it_stands(
    sources: dict[str, SourceRow],
    syncs: Sequence[SyncRow],
    counts: Counter[str],
    running: Sequence[ActiveRun],
) -> tuple[StageState, str, str | None, str]:
    """The state, why, what to do next, and where."""
    ready = counts[DocumentState.READY]
    if running:
        return StageState.RUNNING, f"{running[0].name}.", None, "/sources"
    if not sources and not counts.total():
        return (
            StageState.NOT_STARTED,
            "There is no source yet.",
            "Connect a source, or add files.",
            "/sources",
        )
    for source in sources.values():
        if source.question is not None:
            return (
                StageState.NEEDS_ATTENTION,
                f"“{source.name}” waits for a decision before it brings in anything.",
                "Open the source, and answer its question.",
                f"/sources/connections/{source.id}",
            )
    for sync in syncs:
        if sync.source_id in sources and sync.state == SyncState.FAILED:
            name = sources[sync.source_id].name
            return (
                StageState.FAILED,
                " ".join(filter(None, [f"The last sync of “{name}” failed.", sync.error])),
                sync.error_next_step or "Open the source, and start the sync again.",
                f"/sources/connections/{sync.source_id}",
            )
    if count := counts[DocumentState.STORED]:
        return StageState.RUNNING, f"{_documents(count)} still to be read.", None, "/sources"
    if count := counts[DocumentState.NEEDS_REVIEW]:
        return (
            StageState.NEEDS_ATTENTION,
            f"{_documents(count)} for a person to check.",
            "Check the text of each, or leave it out.",
            "/sources/review",
        )
    if count := counts[DocumentState.HELD]:
        return (
            StageState.NEEDS_ATTENTION,
            f"{_documents(count)} for a person, because it is unusual for its source."
            if count == 1
            else f"{_documents(count)} for a person, because they are unusual for their sources.",
            "Release or reject them.",
            "/sources/held",
        )
    if ready:
        words = "1 document is ready." if ready == 1 else f"{ready:,} documents are ready."
        return StageState.DONE, words, None, "/sources/documents"
    if not any(sync.source_id in sources for sync in syncs):
        return (
            StageState.NOT_STARTED,
            "No source has been synced yet.",
            "Open a source, and start its first sync.",
            "/sources",
        )
    return (
        StageState.NEEDS_ATTENTION,
        "The sources have no document that can be used.",
        "Look at the report of the last sync. It says why each file was left out.",
        "/sources",
    )


def _documents(count: int) -> str:
    return "1 document waits" if count == 1 else f"{count:,} documents wait"
