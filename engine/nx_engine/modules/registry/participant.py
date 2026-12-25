"""What `registry` says to `projects`: how far a model line is with its release, what stops an
archive or a delete, and what is kept afterwards."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from nx_engine.contracts.projects import (
    LineAction,
    LineBlocker,
    LineHolding,
    Projects,
    Stage,
    StageState,
    StageStatus,
)
from nx_engine.contracts.registry import GateKind, GateState, VersionStatus
from nx_engine.contracts.security import Audit
from nx_engine.modules.registry.cards import CardKind
from nx_engine.modules.registry.gates import GateService, decision_of
from nx_engine.modules.registry.models import (
    CardCopyRow,
    CardTextRow,
    ChartRow,
    DecisionRow,
    DecisionSubjectRow,
    ExportRow,
    GateRow,
    GateSettingRow,
    LineRow,
    PackRow,
    SignatureRow,
    StandInRow,
    StatementRow,
    StatusChangeRow,
    VersionRow,
)
from nx_engine.modules.registry.ports import (
    CHART,
    EVIDENCE_PACK,
    Clock,
    FileStore,
    OpenSession,
    practice_projects,
)
from nx_engine.modules.registry.tickets.service import Tickets

IN_SERVICE = {
    VersionStatus.LIVE: "answers real users",
    VersionStatus.CANARY: "answers a part of the real requests",
    VersionStatus.SHADOW: "gets a copy of the real requests",
}
_OF_A_VERSION = (
    StatusChangeRow,
    SignatureRow,
    StatementRow,
    ExportRow,
    ChartRow,
    PackRow,
    CardCopyRow,
)
_KEPT = "An auditor can ask for the evidence of a decision long after the model line is gone"
_GONE = "The model line was deleted."


class ApproveStage:
    """The ``LineParticipant`` and the ``ProjectParticipant`` of this module."""

    module = "registry"
    stages = (Stage.APPROVE,)

    def __init__(
        self,
        *,
        session: OpenSession,
        read_session: OpenSession,
        projects: Projects,
        gates: GateService,
        tickets: Tickets,
        files: FileStore,
        audit: Audit,
        clock: Clock,
    ) -> None:
        self._session = session
        self._read = read_session
        self._projects = projects
        self._gates = gates
        self._tickets = tickets
        self._files = files
        self._audit = audit
        self._clock = clock

    # The stage

    def stage_status(self, line_id: str, stage: Stage) -> StageStatus:
        path = f"/registry?line={line_id}"

        def status(
            state: StageState,
            reason: str,
            next_step: str | None = None,
            *,
            at: datetime | None = None,
            screen_path: str = path,
        ) -> StageStatus:
            return StageStatus(
                stage=stage,
                state=state,
                reason=reason,
                next_step=next_step,
                screen_path=screen_path,
                changed_at=at,
            )

        with self._read() as session:
            newest = session.scalar(
                select(VersionRow)
                .where(VersionRow.line_id == line_id)
                .order_by(VersionRow.number.desc())
                .limit(1)
            )
            if newest is None:
                return status(
                    StageState.WAITING, "There is no model version yet.", "Train a model first."
                )
            if questions := self._open_gates(session, line_id, GateKind.PROMOTION):
                question = questions[0]
                name = question.request["subjects"][0]["name"]
                return status(
                    StageState.NEEDS_ATTENTION,
                    f"The release of {name} waits for a decision.",
                    "Open it, and approve or refuse it.",
                    screen_path=f"/registry/gates/{question.id}",
                )
            found = session.execute(
                select(DecisionRow, VersionRow.number)
                .join(DecisionSubjectRow, DecisionSubjectRow.decision_id == DecisionRow.id)
                .join(VersionRow, VersionRow.id == DecisionSubjectRow.id)
                .join(GateRow, GateRow.id == DecisionRow.gate_id)
                .where(VersionRow.line_id == line_id, GateRow.kind == GateKind.PROMOTION)
                .order_by(DecisionRow.decided_at.desc(), DecisionRow.id.desc())
                .limit(1)
            ).first()
            name = f"v{newest.number}"
            is_tested = bool(newest.scores)
        if found is None:
            if is_tested:
                return status(
                    StageState.NOT_STARTED,
                    f"{name} was tested, and nobody has asked for its release yet.",
                    f"Open {name}, and ask for its release.",
                )
            return status(
                StageState.WAITING,
                f"{name} was not tested yet.",
                "Test it, and compare the scores.",
            )
        row, number = found
        decision = decision_of(row)
        if not decision.is_approved:
            return status(
                StageState.FAILED,
                f"v{number} was refused: {decision.reason}",
                "Train or choose a better version, and ask again.",
                at=decision.decided_at,
            )
        if not decision.is_valid(self._clock()):
            ended = decision.end_reason or "It was an exception for a limited time."
            return status(
                StageState.NEEDS_ATTENTION,
                f"The release of v{number} has ended. {ended}",
                "Ask for a new release.",
                at=decision.decided_at,
            )
        return status(StageState.DONE, f"v{number} is released.", at=decision.decided_at)

    @staticmethod
    def _open_gates(
        session: Session, line_id: str, kind: GateKind | None = None
    ) -> Sequence[GateRow]:
        query = select(GateRow).where(
            GateRow.state == GateState.OPEN, GateRow.request["line_id"].as_string() == line_id
        )
        if kind is not None:
            query = query.where(GateRow.kind == kind)
        return session.scalars(query.order_by(GateRow.opened_at.desc(), GateRow.id.desc())).all()

    # A model line is archived or deleted

    def blockers(self, line_id: str, action: LineAction) -> Sequence[LineBlocker]:
        with self._read() as session:
            rows = session.scalars(
                select(VersionRow)
                .where(VersionRow.line_id == line_id, VersionRow.status.in_(IN_SERVICE))
                .order_by(VersionRow.number)
            )
            return [
                LineBlocker(
                    reason=f"v{row.number} {IN_SERVICE[VersionStatus(row.status)]}.",
                    next_step="Open the version, and take it out of service first.",
                )
                for row in rows
            ]

    def holdings(self, line_id: str) -> Sequence[LineHolding]:
        with self._read() as session:
            all_ids = _versions(session, line_id)
            kept = self._with_evidence(session, line_id, all_ids)
        found = (
            LineHolding(kind="model versions", count=len(all_ids) - len(kept)),
            LineHolding(
                kind="model versions with decisions and evidence",
                count=len(kept),
                kept_because=_KEPT,
            ),
        )
        return [one for one in found if one.count]

    def delete_line(self, line_id: str) -> None:
        """Deletes the versions that nobody ever decided about, and that never answered anybody.
        The others stay with their evidence, and can still be looked at."""
        with self._session() as session:
            for gate in self._open_gates(session, line_id):
                self._gates.withdraw_in(session, gate, _GONE)
            line = session.get(LineRow, line_id, with_for_update=True)
            if line is None:
                return
            all_ids = _versions(session, line_id)
            gone = sorted(all_ids - self._with_evidence(session, line_id, all_ids))
            for version_id in gone:
                for kind, object_id in _with_files(session, version_id):
                    self._files.release(kind, object_id)
                _delete_version(session, version_id)
            session.flush()
            if len(gone) == len(all_ids):
                session.delete(line)
            if not gone:
                return
            self._audit.record(
                "registry.versions_deleted",
                "model_line",
                line_id,
                {"versions": len(gone), "kept": len(all_ids) - len(gone)},
                project_id=line.project_id,
                session=session,
            )

    def _with_evidence(self, session: Session, line_id: str, ids: Collection[str]) -> set[str]:
        """The versions that somebody decided about, or that have been in service, and those that
        a version of another line was made from. Nothing of the practice project is evidence, so
        that a user can delete it and begin again."""
        line = session.get(LineRow, line_id)
        if line is None or practice_projects(self._projects)(line.project_id):
            return set()
        of_line = select(VersionRow.id).where(VersionRow.line_id == line_id)
        decided = select(DecisionSubjectRow.id).where(DecisionSubjectRow.id.in_(of_line))
        served = select(StatusChangeRow.version_id).where(
            StatusChangeRow.line_id == line_id, StatusChangeRow.after.in_(IN_SERVICE)
        )
        parents = select(VersionRow.parent_version_id).where(
            VersionRow.line_id != line_id, VersionRow.parent_version_id.in_(of_line)
        )
        kept = {id for query in (decided, served, parents) for id in session.scalars(query)}
        return {id for id in ids if id in kept}

    # A project is archived or deleted

    def project_blockers(self, project_id: str, action: LineAction) -> Sequence[LineBlocker]:
        return ()

    def project_holdings(self, project_id: str) -> Sequence[LineHolding]:
        with self._read() as session:
            decisions = len(
                session.scalars(
                    select(DecisionRow.id)
                    .join(GateRow, GateRow.id == DecisionRow.gate_id)
                    .where(GateRow.project_id == project_id)
                ).all()
            )
        found = (
            LineHolding(kind="decisions", count=decisions, kept_because=_KEPT),
            LineHolding(
                kind="connections to a ticket tool",
                count=int(self._tickets.tool(project_id) is not None),
            ),
        )
        return [one for one in found if one.count]

    def delete_project(self, project_id: str) -> None:
        """The rules of the project go. What people decided stays."""
        self._tickets.end(project_id)
        with self._session() as session:
            open_gates = session.scalars(
                select(GateRow).where(
                    GateRow.project_id == project_id, GateRow.state == GateState.OPEN
                )
            ).all()
            for gate in open_gates:
                self._gates.withdraw_in(session, gate, "The project was deleted.")
            session.execute(delete(GateSettingRow).where(GateSettingRow.project_id == project_id))
            session.execute(delete(StandInRow).where(StandInRow.project_id == project_id))


def _versions(session: Session, line_id: str) -> set[str]:
    return set(session.scalars(select(VersionRow.id).where(VersionRow.line_id == line_id)))


def _with_files(session: Session, version_id: str) -> Sequence[tuple[str, str]]:
    """The version and what belongs to it that keeps a file in the store."""
    charts = select(ChartRow.id).where(ChartRow.version_id == version_id)
    packs = select(PackRow.id).where(PackRow.version_id == version_id)
    return [
        ("registry.version", version_id),
        *((CHART, it) for it in session.scalars(charts)),
        *((EVIDENCE_PACK, it) for it in session.scalars(packs)),
    ]


def _delete_version(session: Session, version_id: str) -> None:
    for table in _OF_A_VERSION:
        session.execute(delete(table).where(table.version_id == version_id))
    session.execute(
        delete(CardTextRow).where(
            CardTextRow.kind == CardKind.MODEL, CardTextRow.subject_id == version_id
        )
    )
    session.delete(session.get_one(VersionRow, version_id))
