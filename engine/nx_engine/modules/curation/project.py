"""What `curation` keeps for a project, how far it is, what it leaves out, and how all of it is
deleted."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import sqlalchemy as sa

from nx_engine.contracts.projects import (
    CountedUnit,
    LineAction,
    LineBlocker,
    LineHolding,
    LostItem,
    Projects,
    RowScope,
    RowStep,
    Stage,
    StageStatus,
    StepLoss,
)
from nx_engine.contracts.security import THE_APP, Security
from nx_engine.core import db, jobs, registry
from nx_engine.core.types import PageRequest

from .by_hand.replay import ChunkEditState
from .chunks import WAITING_TITLES, Chunks, Today, Waiting
from .concept_map import EntryState
from .models import (
    Base,
    CategoryRow,
    ChunkEditRow,
    ChunkRow,
    CutRow,
    DatasetChunkRow,
    DatasetUseRow,
    MapCaseRow,
    MapConflictRow,
    MapEntryRow,
    MapLineRow,
    MapNeedRow,
    MapTrialRow,
    RemovalRow,
    SampleRow,
    VersionDecisionRow,
)
from .screening import stand_in_key_name
from .stage import stage_status
from .trials import OPEN

DOCUMENTS, PASSAGES = "documents", "passages"
NOT_CUT = "not_cut"
"""The loss that no document causes: a run has not cut it yet."""
_OF_A_LINE: tuple[type[Base], ...] = (
    MapCaseRow,
    MapConflictRow,
    MapNeedRow,
    MapTrialRow,
    MapLineRow,
)


class CurationOfAProject:
    """What `projects` asks each module that keeps data for a project."""

    module = "curation"
    stages = (Stage.CURATE,)

    def __init__(self, chunks: Chunks) -> None:
        self._chunks = chunks

    # ---- A model line ------------------------------------------------------------------

    # Curation works for the whole project, so it says the same to each line. Only what the concept map
    # does for a line belongs to that line.

    def stage_status(self, line_id: str, stage: Stage) -> StageStatus:
        project_id = registry.get(Projects).get_line(line_id).project_id
        return stage_status(self._chunks, project_id, active_jobs(project_id))

    def blockers(self, line_id: str, action: LineAction) -> Sequence[LineBlocker]:
        return _open_trials(MapTrialRow.line_id == line_id)

    def holdings(self, line_id: str) -> Sequence[LineHolding]:
        queries = {
            "comparisons of the concept map": _of_line(MapTrialRow, line_id),
            "answers that contradict each other": _of_line(MapConflictRow, line_id),
        }
        return _holdings(queries)

    def delete_line(self, line_id: str) -> None:
        with db.session() as session:
            line = session.get(MapLineRow, line_id)
            if line is None:
                return
            for table in _OF_A_LINE:
                session.execute(sa.delete(table).where(table.__table__.c.line_id == line_id))
            registry.get(Security).audit.record(
                "curation.map_line_deleted",
                "model_line",
                line_id,
                {},
                project_id=line.project_id,
                actor=THE_APP,
                session=session,
            )

    # ---- Archive and delete ------------------------------------------------------------

    def project_blockers(self, project_id: str, action: LineAction) -> Sequence[LineBlocker]:
        return [
            LineBlocker(
                reason=f"“{job.title}” has not ended.",
                next_step="Wait until it has ended, or cancel it.",
                job_id=job.id,
            )
            for job in active_jobs(project_id)
        ] + _open_trials(MapTrialRow.project_id == project_id)

    def project_holdings(self, project_id: str) -> Sequence[LineHolding]:
        chunks = sa.select(sa.func.sum(CutRow.chunk_count)).where(CutRow.project_id == project_id)
        queries: dict[str, sa.Select[Any]] = {
            "chunks": chunks,
            "categories": _count(CategoryRow, project_id),
            "removed copies": _count(RemovalRow, project_id).where(RemovalRow.undone_at.is_(None)),
            "decisions about old versions": _count(VersionDecisionRow, project_id),
            "changes to chunks by hand": _count(ChunkEditRow, project_id).where(
                ChunkEditRow.state != ChunkEditState.UNDONE
            ),
            "marked samples": _count(SampleRow, project_id),
            "entries of the concept map": _count(MapEntryRow, project_id).where(
                MapEntryRow.state != EntryState.REJECTED
            ),
            "comparisons of the concept map": _count(MapTrialRow, project_id),
        }
        return _holdings(queries)

    def delete_project(self, project_id: str) -> None:
        """Everything goes. Datasets keep their own rows, and `datasets` deletes those."""
        for job in active_jobs(project_id):
            jobs.cancel(job.id)
        cuts = sa.select(CutRow.id).where(CutRow.project_id == project_id)
        uses = sa.select(DatasetUseRow.dataset_version_id).where(
            DatasetUseRow.project_id == project_id
        )
        with db.session() as session:
            count = 0
            for query in (
                sa.delete(ChunkRow).where(ChunkRow.cut_id.in_(cuts)),
                sa.delete(DatasetChunkRow).where(DatasetChunkRow.dataset_version_id.in_(uses)),
                *(
                    sa.delete(table).where(table.c.project_id == project_id)
                    for table in Base.metadata.sorted_tables
                    if "project_id" in table.c
                ),
            ):
                count += session.execute(query).rowcount  # type: ignore[attr-defined]
            if count:
                registry.get(Security).audit.record(
                    "curation.project_data_deleted",
                    "project",
                    project_id,
                    {"row_count": count},
                    project_id=project_id,
                    actor=THE_APP,
                    session=session,
                )
        registry.get(Security).secrets.delete(stand_in_key_name(project_id))

    # ---- What is left out ----------------------------------------------------------------

    def row_steps(self, scope: RowScope) -> Sequence[RowStep]:
        """Curation works for the whole project, so every line and version gets these numbers."""
        today = self._chunks.today(scope.project_id)
        chunks = sum(row.chunk_count for row in today.fresh.values())
        place = f"/curation?project={scope.project_id}"
        return [
            RowStep(
                id=DOCUMENTS,
                stage=Stage.CURATE,
                title="Choose documents",
                unit=CountedUnit.DOCUMENT,
                start=len(today.now),
                losses=[
                    StepLoss(id=key, reason=TITLES[key], count=len(ids))
                    for key, ids in _lost(today).items()
                ],
                screen_path=place,
            ),
            RowStep(
                id=PASSAGES,
                stage=Stage.CURATE,
                title="Cut into passages",
                unit=CountedUnit.PASSAGE,
                start=chunks,
                screen_path=f"{place}&tab=chunks",
            ),
        ]

    def lost_items(
        self, scope: RowScope, step_id: str, loss_id: str, *, after: str | None, limit: int
    ) -> Sequence[LostItem]:
        if step_id != DOCUMENTS:
            return []
        today = self._chunks.today(scope.project_id)
        ids = sorted(key for key in _lost(today).get(loss_id, ()) if after is None or key > after)
        return [
            LostItem(
                id=document_id,
                name=today.now[document_id].document.name,
                reasons=[TITLES[reason] for reason in today.waiting.get(document_id, (NOT_CUT,))],
                screen_path=_screen(scope.project_id, document_id, loss_id),
            )
            for document_id in ids[:limit]
        ]


TITLES: Mapping[str, str] = {
    **{str(key): title for key, title in WAITING_TITLES.items()},
    NOT_CUT: "New or changed, and not cut yet",
}


def _lost(today: Today) -> dict[str, list[str]]:
    """The documents that give no chunks, by the reason that counts first."""
    found: dict[str, list[str]] = {key: [] for key in TITLES}
    for document_id, reasons in today.waiting.items():
        found[reasons[0]].append(document_id)
    found[NOT_CUT] += today.to_cut
    return found


def _screen(project_id: str, document_id: str, loss_id: str) -> str:
    """Where a person can do something about it."""
    tabs = {
        Waiting.COPY: "duplicates",
        Waiting.RETIRED: "versions",
        Waiting.NOT_SORTED: "categories",
        NOT_CUT: "chunks",
    }
    if tab := tabs.get(loss_id):
        return f"/curation?project={project_id}&tab={tab}"
    return f"/curation/privacy/documents/{document_id}?project={project_id}"


def _holdings(queries: Mapping[str, sa.Select[Any]]) -> list[LineHolding]:
    with db.read_session() as session:
        found = {kind: session.scalar(query) or 0 for kind, query in queries.items()}
    return [LineHolding(kind=kind, count=count) for kind, count in found.items() if count]


def _open_trials(whose: sa.ColumnElement[bool]) -> list[LineBlocker]:
    """A comparison of the concept map trains models of its own."""
    with db.read_session() as session:
        found = session.scalar(
            sa.select(sa.func.count()).where(whose, MapTrialRow.state.in_([*OPEN]))
        )
    if not found:
        return []
    return [
        LineBlocker(
            reason="A comparison of the concept map has not ended.",
            next_step="Wait until it has ended, or stop it in “Curation”.",
        )
    ]


def _of_line(table: type[Base], line_id: str) -> sa.Select[int]:
    return sa.select(sa.func.count()).where(table.__table__.c.line_id == line_id)


def _count(table: type[Base], project_id: str) -> sa.Select[int]:
    columns = table.__table__.c
    return sa.select(sa.func.count()).where(columns.project_id == project_id)


def active_jobs(project_id: str) -> list[jobs.Job]:
    found = jobs.find(PageRequest(limit=200), states=jobs.ACTIVE, project_id=project_id)
    return [job for job in found.items if job.kind.startswith("curation.")]
