"""How far the step "Curate" is, for the page of a model line. It is asked each time that somebody opens
the page, so it only counts rows."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from nx_engine.contracts.projects import ActiveRun, Stage, StageState, StageStatus
from nx_engine.contracts.sources import DocumentFilter, Sources
from nx_engine.core import db, jobs, registry

from .chunks import Chunks
from .models import AssignmentRow, CutRow, ScreeningRow
from .screening import PrivacyStatus


def stage_status(chunks: Chunks, project_id: str, active: Sequence[jobs.Job]) -> StageStatus:
    place = f"/curation?project={project_id}"

    def status(
        state: StageState, reason: str, next_step: str | None = None, tab: str = ""
    ) -> StageStatus:
        return StageStatus(
            stage=Stage.CURATE,
            state=state,
            reason=reason,
            next_step=next_step,
            screen_path=place + (f"&tab={tab}" if tab else ""),
            changed_at=changed_at,
            active_runs=[
                ActiveRun(run_id=job.id, name=job.title, job_id=job.id, started_at=job.created_at)
                for job in active
            ],
        )

    chunk_set = chunks.set_in_use(project_id)
    here = CutRow.chunk_set_id == (chunk_set.id if chunk_set else "")
    with db.read_session() as session:
        passages, documents, changed_at = session.execute(
            sa.select(
                sa.func.coalesce(sa.func.sum(CutRow.chunk_count), 0),
                sa.func.count(sa.distinct(CutRow.document_id)),
                sa.func.max(CutRow.created_at),
            ).where(here, CutRow.current, CutRow.chunk_count > 0)
        ).one()
        held = session.scalar(
            sa.select(sa.func.count()).where(
                ScreeningRow.project_id == project_id,
                ScreeningRow.current,
                ScreeningRow.status == PrivacyStatus.HELD,
            )
        )
        unsorted = session.scalar(
            sa.select(sa.func.count()).where(
                AssignmentRow.project_id == project_id,
                AssignmentRow.present,
                AssignmentRow.review_reason.is_not(None),
            )
        )
    if active:
        return status(StageState.RUNNING, f"{active[0].title}.")
    if not _any_document(DocumentFilter(project_id=project_id)):
        return status(
            StageState.WAITING, "There is no document that can be used yet.", "Add documents first."
        )
    if held:
        return status(
            StageState.NEEDS_ATTENTION,
            f"{_documents(held)} on hold because of personal data.",
            "Release each one, or keep it out.",
            "privacy",
        )
    if unsorted:
        return status(
            StageState.NEEDS_ATTENTION,
            f"{_documents(unsorted)} not in a category for sure.",
            "Choose the category of each one.",
            "categories",
        )
    if chunk_set is None or not passages:
        return status(
            StageState.NOT_STARTED,
            "No document is cut into passages yet.",
            "Check the documents for personal data, sort them, and cut them.",
        )
    since = DocumentFilter(project_id=project_id, changed_since=chunk_set.finished_at)
    is_old = chunks.settings(project_id).version != chunk_set.settings_version
    if is_old or _any_document(since):
        return status(
            StageState.OUT_OF_DATE,
            f"The {'settings' if is_old else 'documents'} have changed since the last cut.",
            "Cut the documents again. Only what has changed is worked on.",
            "chunks",
        )
    return status(
        StageState.DONE,
        f"{_amount(passages, 'passage')} from {_amount(documents, 'document')}.",
        tab="chunks",
    )


def _any_document(wanted: DocumentFilter) -> bool:
    return bool(registry.get(Sources).list_documents(wanted, limit=1).items)


def _documents(count: int) -> str:
    return "One document is" if count == 1 else f"{count:,} documents are"


def _amount(count: int, name: str) -> str:
    return f"{count:,} {name}{'' if count == 1 else 's'}"
