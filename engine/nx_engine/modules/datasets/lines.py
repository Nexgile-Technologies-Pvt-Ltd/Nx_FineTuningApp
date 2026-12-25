"""What `datasets` tells `projects` about a model line or a project: how the dataset stands, what
stops an archive or a delete, what is kept, and where rows were lost."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from nx_engine.contracts.datasets import CheckResult, ReviewState, RowKind, RowPurpose, VersionState
from nx_engine.contracts.projects import (
    ActiveRun,
    CountedUnit,
    LineAction,
    LineBlocker,
    LineHolding,
    LostItem,
    RowScope,
    RowStep,
    Stage,
    StageState,
    StageStatus,
    StepLoss,
)
from nx_engine.contracts.registry import Registry
from nx_engine.contracts.registry import VersionNotFoundError as ModelNotFoundError
from nx_engine.contracts.training import RunNotFoundError, Training
from nx_engine.modules.datasets import store
from nx_engine.modules.datasets.models import (
    CallersRecord,
    DatasetRecord,
    ImportRecord,
    MemberRecord,
    MixRecord,
    OverrideRecord,
    RubricRecord,
    RunRecord,
    TestCaseRecord,
    UseRecord,
    VersionRecord,
)
from nx_engine.modules.datasets.runs import ACTIVE, WORK, RunKind
from nx_engine.modules.datasets.support import question_of

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService

STEP = "rows"
_REASONS = {
    "not_supported": "The passage does not support the answer",
    "rejected": "Rejected by a reviewer",
    "by_user": "Left out by a person",
    "not_better": "The better answer is not better than the worse one",
    "answered": "A document has the answer that should be in none",
    "prompt_limit": "The same question has enough pairs already",
    "copy": "Another row asks and answers the same",
    "contradicts": "A person decided that another answer is right",
    "for_testing": "It asks nearly the same as a conversation that is for testing",
}
_NAME = 200


class DatasetsOfALine:
    """The `LineParticipant`, `ProjectParticipant` and `StepParticipant` of this module."""

    module = "datasets"
    stages = (Stage.BUILD_DATASET,)

    def __init__(
        self,
        datasets: DatasetsService,
        *,
        training: Callable[[], Training],
        models: Callable[[], Registry],
    ) -> None:
        self._datasets = datasets
        self._training = training
        self._models = models

    # Which versions

    @staticmethod
    def _of_line(line_id: str) -> Any:
        return DatasetRecord.line_id == line_id

    @staticmethod
    def _of_project(project_id: str) -> Any:
        """Only datasets without a model line. The others are asked for with their line."""
        return (DatasetRecord.project_id == project_id) & DatasetRecord.line_id.is_(None)

    @staticmethod
    def _versions(session: Session, where: Any) -> list[tuple[VersionRecord, DatasetRecord]]:
        """The versions that are there, newest first."""
        return [
            (version, dataset)
            for version, dataset in session.execute(
                select(VersionRecord, DatasetRecord)
                .join(DatasetRecord, DatasetRecord.id == VersionRecord.dataset_id)
                .where(where, VersionRecord.state != "deleted")
                .order_by(VersionRecord.key.desc())
            )
        ]

    # The stage

    def stage_status(self, line_id: str, stage: Stage) -> StageStatus:
        with self._datasets.reading() as session:
            versions = self._versions(session, self._of_line(line_id))
            active = self._active(session, versions)
            frozen = max(
                (v for v, _ in versions if v.frozen_at is not None),
                key=lambda v: (v.frozen_at, v.key),
                default=None,
            )
            draft = next((v for v, _ in versions if v.state == VersionState.DRAFT), None)
            names = {v.key: f"“{d.name}” version {v.number}" for v, d in versions}
            blockers = []
            if frozen is None and draft is not None and not active:
                blockers = self._datasets.blockers(session, draft)
            next_step: str | None = None
            narrowed = None if active else self._narrowed(session, versions, frozen)
            if active:
                state, reason = StageState.RUNNING, f"{active[0].name}."
            elif narrowed is not None:
                version, documents = narrowed
                frozen = version
                more = f" and {len(documents) - 1:,} more" if len(documents) > 1 else ""
                state = StageState.NEEDS_ATTENTION
                reason = (
                    f"Somebody may not see “{documents[0]}”{more} any more, and {names[version.key]} was made "
                    "from it."
                )
                next_step = (
                    "Open the audience of the version and look at who can call the models. A live model stays on "
                    "until you decide."
                )
            elif frozen is not None:
                rows = self._datasets.count_rows(session, frozen)
                state, reason = StageState.DONE, f"{names[frozen.key]} has {rows:,} rows."
            elif draft is None:
                state, reason = StageState.NOT_STARTED, "There is no dataset yet."
                next_step = "Let a model write questions and answers, or import a file."
            elif blockers:
                state, reason = StageState.NEEDS_ATTENTION, blockers[0].detail
                next_step = blockers[0].next_step
            else:
                state = StageState.NEEDS_ATTENTION
                reason = f"{names[draft.key]} is still a draft."
                next_step = "Freeze it, so that a model can be trained on it."
            shown = frozen or draft
            return StageStatus(
                stage=stage,
                state=state,
                reason=reason,
                next_step=next_step,
                screen_path=f"/datasets?line={line_id}"
                if shown is None
                else f"/datasets/versions/{shown.id}",
                changed_at=None if frozen is None else frozen.frozen_at,
                active_runs=active,
            )

    def _narrowed(
        self,
        session: Session,
        versions: Sequence[tuple[VersionRecord, DatasetRecord]],
        newest: VersionRecord | None,
    ) -> tuple[VersionRecord, tuple[str, ...]] | None:
        """The newest version whose documents fewer people may see now than when it was frozen. Versions that
        nothing was built on do not matter, except the last one, which comes next."""
        used = set(
            session.scalars(
                select(UseRecord.version_key).where(
                    UseRecord.version_key.in_([v.key for v, _ in versions])
                )
            )
        )
        for version, _ in versions:
            if version.frozen_at is not None and (version is newest or version.key in used):
                documents = self._datasets.audiences.narrowed(session, version)
                if documents:
                    return version, documents
        return None

    @staticmethod
    def _active(
        session: Session, versions: Sequence[tuple[VersionRecord, DatasetRecord]]
    ) -> list[ActiveRun]:
        names = {v.key: f"“{d.name}” version {v.number}" for v, d in versions}
        runs = [
            ActiveRun(
                run_id=run.id,
                name=f"{WORK[RunKind(run.kind)]} for {names[run.version_key]}",
                started_at=run.created_at,
            )
            for run in session.scalars(
                select(RunRecord).where(
                    RunRecord.version_key.in_(names), RunRecord.state.in_([s.value for s in ACTIVE])
                )
            )
        ]
        return runs + [
            ActiveRun(
                run_id=record.id,
                name=f"Reading “{record.file_name}” into {names[record.version_key]}",
                job_id=record.job_id,
                started_at=record.created_at,
            )
            for record in session.scalars(
                select(ImportRecord).where(ImportRecord.version_key.in_(names), ImportRecord.active)
            )
        ]

    # Before an archive or a delete

    def blockers(self, line_id: str, action: LineAction) -> Sequence[LineBlocker]:
        return self._blockers(self._of_line(line_id))

    def project_blockers(self, project_id: str, action: LineAction) -> Sequence[LineBlocker]:
        return self._blockers(self._of_project(project_id))

    def _blockers(self, where: Any) -> list[LineBlocker]:
        with self._datasets.reading() as session:
            return [
                LineBlocker(
                    reason=f"{run.name} has not ended.",
                    next_step="Wait until it has ended, or cancel it.",
                    job_id=run.job_id,
                )
                for run in self._active(session, self._versions(session, where))
            ]

    def holdings(self, line_id: str) -> Sequence[LineHolding]:
        return self._holdings(self._of_line(line_id), line_id)

    def project_holdings(self, project_id: str) -> Sequence[LineHolding]:
        return self._holdings(self._of_project(project_id), None)

    def _holdings(self, where: Any, line_id: str | None) -> list[LineHolding]:
        with self._datasets.reading() as session:
            versions = self._versions(session, where)
            kept = self._used_elsewhere(session, versions, line_id)
        out = [LineHolding(kind="dataset versions", count=len(versions) - len(kept))]
        if kept:
            out.append(
                LineHolding(
                    kind="dataset versions",
                    count=len(kept),
                    kept_because="a model of another model line was trained on them",
                )
            )
        return [holding for holding in out if holding.count]

    def _used_elsewhere(
        self,
        session: Session,
        versions: Sequence[tuple[VersionRecord, DatasetRecord]],
        line_id: str | None,
    ) -> set[int]:
        """The versions that a run or a model of another line was made from.

        A run that is not there any more does not count. So it does not matter whether `training`
        or this module deletes its part first.
        """
        return {
            use.version_key
            for use in session.scalars(
                select(UseRecord).where(UseRecord.version_key.in_([v.key for v, _ in versions]))
            )
            if self._line_of(use) not in (None, line_id)
        }

    def _line_of(self, use: UseRecord) -> str | None:
        try:
            if use.user_kind == "model_version":
                return self._models().get(use.user_id).line_id
            return self._training().get_run(use.user_id).line_id
        except (ModelNotFoundError, RunNotFoundError):
            return None

    # Delete

    def delete_line(self, line_id: str) -> None:
        self._delete(self._of_line(line_id), line_id, scope=line_id)

    def delete_project(self, project_id: str) -> None:
        self._delete(self._of_project(project_id), None, scope=project_id)

    def _delete(self, where: Any, line_id: str | None, *, scope: str) -> None:
        with self._datasets.reading() as session:
            versions = self._versions(session, where)
            kept = self._used_elsewhere(session, versions, line_id)
            keys = [v.key for v, _ in versions if v.key not in kept]
        with self._datasets.session() as session:
            for version, dataset in self._versions(session, where):
                if version.key in keys:
                    session.execute(delete(UseRecord).where(UseRecord.version_key == version.key))
                    self._datasets.remove(session, version, dataset)
                else:
                    # Its line goes away. The version stays in the project.
                    dataset.line_id = None
            for table in (RubricRecord, MixRecord):
                session.execute(delete(table).where(table.scope == scope))
            self._datasets.copies.forget_scope(session, scope)
            if line_id is not None:
                for of_line in (TestCaseRecord, CallersRecord, OverrideRecord):
                    session.execute(delete(of_line).where(of_line.line_id == line_id))
        self._datasets.clean_up()

    # Where rows were lost

    def _chosen(self, session: Session, scope: RowScope) -> list[VersionRecord]:
        """One version, or the newest one of each dataset of the line."""
        versions = [v for v, _ in self._versions(session, self._of_line(scope.line_id))]
        if scope.version_id is not None:
            return [self._datasets.find(session, scope.version_id)[0]]
        newest: dict[str, VersionRecord] = {}
        for version in versions:
            if version.number > getattr(newest.get(version.dataset_id), "number", 0):
                newest[version.dataset_id] = version
        return sorted(newest.values(), key=lambda v: v.key)

    def row_steps(self, scope: RowScope) -> Sequence[RowStep]:
        m = MemberRecord
        with self._datasets.reading() as session:
            versions = self._chosen(session, scope)
            if not versions:
                return ()
            counts = {
                reason: count
                for reason, count in session.execute(
                    select(m.left_out, func.count())
                    .where(m.version_key.in_([v.key for v in versions]))
                    .group_by(m.left_out)
                )
            }
        return (
            RowStep(
                id=STEP,
                stage=Stage.BUILD_DATASET,
                title="Check and review rows",
                unit=CountedUnit.ROW,
                start=sum(counts.values()),
                losses=[
                    StepLoss(id=reason, reason=words, count=counts[reason])
                    for reason, words in _REASONS.items()
                    if counts.get(reason)
                ],
                screen_path=f"/datasets/versions/{versions[0].id}"
                if len(versions) == 1
                else f"/datasets?line={scope.line_id}",
            ),
        )

    def lost_items(
        self, scope: RowScope, step_id: str, loss_id: str, *, after: str | None, limit: int
    ) -> Sequence[LostItem]:
        """The rows, with an ID that names the version and the position, such as `<ID>:12`."""
        if step_id != STEP or loss_id not in _REASONS:
            return ()
        m = MemberRecord
        first, _, place = (after or "").rpartition(":")
        hidden = self._datasets.hidden_rows()
        out: list[LostItem] = []
        with self._datasets.reading() as session:
            versions = self._chosen(session, scope)
            ids = [v.id for v in versions]
            for version in versions[ids.index(first) if first in ids else 0 :]:
                query = store.member_query().where(
                    m.version_key == version.key, m.left_out == loss_id
                )
                if version.id == first and place.isdecimal():
                    query = query.where(m.position > int(place))
                found = session.execute(query.order_by(m.position).limit(limit - len(out))).all()
                for row in store.load(session, found):
                    reasons = [_REASONS[loss_id]]
                    if row.check is CheckResult.FAILED:
                        is_pair = row.kind is RowKind.PREFERENCE
                        failed = "not_better" if is_pair else "not_supported"
                        if row.purpose is RowPurpose.NOT_IN_DOCUMENTS:
                            failed = "answered"
                        reasons.append(_REASONS[failed])
                    if row.review is ReviewState.REJECTED:
                        reasons.append(_REASONS["rejected"])
                    blind = row.row_id in hidden
                    out.append(
                        LostItem(
                            id=f"{version.id}:{row.position}",
                            name="A blind test case" if blind else question_of(row)[:_NAME],
                            reasons=tuple(dict.fromkeys(reasons)),
                            screen_path=f"/datasets/versions/{version.id}?row={row.row_id}",
                        )
                    )
                if len(out) >= limit:
                    break
        return out
