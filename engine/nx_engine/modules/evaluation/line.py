"""The stage "Evaluate" of a model line, and what goes when somebody deletes the line or its
project."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from sqlalchemy import delete, func, select

from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.evaluation import GateResult, GateStatus, RunState
from nx_engine.contracts.projects import (
    ActiveRun,
    LineAction,
    LineBlocker,
    LineHolding,
    Stage,
    StageState,
    StageStatus,
)
from nx_engine.contracts.registry import Registry, Version, VersionStatus
from nx_engine.modules.evaluation.judges import UNFINISHED as COMPARING
from nx_engine.modules.evaluation.models import (
    Base,
    GateRow,
    GraderPackageRow,
    JudgeCheckRow,
    LabelRow,
    LeakExceptionRow,
    LeakTestRow,
    LineSettingsRow,
    PolicyRow,
    RunRow,
    TestSetRow,
)
from nx_engine.modules.evaluation.testsets import SessionFactory

_UNFINISHED = (RunState.RUNNING, RunState.PAUSED, RunState.QUEUED)
_IN_PLAY = tuple(it for it in VersionStatus if it is not VersionStatus.RETIRED)
_BY_GATE = {
    GateStatus.PASSED: StageState.DONE,
    GateStatus.NOT_PASSED: StageState.NEEDS_ATTENTION,
    GateStatus.OUT_OF_DATE: StageState.OUT_OF_DATE,
    GateStatus.NOT_MEASURED: StageState.WAITING,
}


class EvaluationOfALine:
    """The `LineParticipant` of this module, and its `ProjectParticipant` too."""

    module = "evaluation"
    stages = (Stage.EVALUATE,)

    def __init__(
        self,
        session: SessionFactory,
        read: SessionFactory,
        *,
        registry: Registry,
        datasets: Datasets,
        gate: Callable[[str], GateResult],
    ) -> None:
        self._session = session
        self._read = read
        self._registry = registry
        self._datasets = datasets
        self._gate = gate

    def stage_status(self, line_id: str, stage: Stage) -> StageStatus:
        with self._read() as db:
            test_sets = db.scalar(
                select(func.count()).select_from(TestSetRow).where(TestSetRow.line_id == line_id)
            )
            open_runs = db.scalars(
                select(RunRow)
                .where(RunRow.line_id == line_id, RunRow.state.in_(_UNFINISHED))
                .order_by(RunRow.created_at)
            ).all()
        if open_runs:
            return self._under_way(stage, open_runs)
        if not test_sets:
            return StageStatus(
                stage=stage,
                state=StageState.NOT_STARTED,
                reason="There is no test set yet.",
                next_step="Make a test set. A version can only be released after a test.",
                screen_path=f"/evaluation?line={line_id}",
            )
        newest = self._newest(line_id)
        if newest is None:
            return StageStatus(
                stage=stage,
                state=StageState.WAITING,
                reason="The test set is ready. No version of the model has been trained yet.",
                next_step="Train a version. You can test stock models before that.",
                screen_path=f"/evaluation/runs?line={line_id}",
            )
        gate = self._gate(newest.id)
        measured = gate.status is not GateStatus.NOT_MEASURED
        return StageStatus(
            stage=stage,
            state=_BY_GATE[gate.status],
            reason=f"{newest.name}: {gate.summary}",
            next_step=None if gate.passed else gate.next_step,
            screen_path=f"/evaluation/versions/{newest.id}",
            changed_at=gate.decided_at if measured else None,
        )

    def _under_way(self, stage: Stage, rows: Sequence[RunRow]) -> StageStatus:
        first = rows[0]
        paused = all(row.state == RunState.PAUSED for row in rows)
        reason = f"The test of {_label(first)} has done {first.cases_done} of {first.cases_total}."
        if paused:
            reason = f"The test of {_label(first)} is paused. {first.failure_reason or ''}".strip()
        elif len(rows) > 1:
            reason = f"{len(rows)} tests wait or run."
        return StageStatus(
            stage=stage,
            state=StageState.NEEDS_ATTENTION if paused else StageState.RUNNING,
            reason=reason,
            next_step="Go on with the run, or stop it." if paused else None,
            screen_path=f"/evaluation/runs/{first.id}",
            active_runs=tuple(
                ActiveRun(run_id=row.id, name=f"Test of {_label(row)}", started_at=row.started_at)
                for row in rows
            ),
        )

    def _newest(self, line_id: str) -> Version | None:
        page = self._registry.list_versions(line_id, statuses=_IN_PLAY, limit=1)
        return next(iter(page.items), None)

    def blockers(self, line_id: str, action: LineAction) -> Sequence[LineBlocker]:
        with self._read() as db:
            runs = db.scalars(
                select(RunRow).where(RunRow.line_id == line_id, RunRow.state.in_(_UNFINISHED))
            ).all()
            judges = db.scalar(
                select(func.count())
                .select_from(JudgeCheckRow)
                .join(TestSetRow, TestSetRow.id == JudgeCheckRow.test_set_id)
                .where(TestSetRow.line_id == line_id, JudgeCheckRow.state.in_(COMPARING))
            )
        found = [
            LineBlocker(
                reason=f"The test of {_label(row)} has not ended.",
                next_step="Wait until it has ended, or stop it on the page “Runs”.",
            )
            for row in runs
        ]
        if judges:
            found.append(
                LineBlocker(
                    reason="A judge is being compared with people.",
                    next_step="Wait until it has ended, or stop it on the page of the judge.",
                )
            )
        return found

    def holdings(self, line_id: str) -> Sequence[LineHolding]:
        of_the_line = select(TestSetRow.id).where(TestSetRow.line_id == line_id)
        counted = (
            ("test sets", select(func.count()).where(TestSetRow.line_id == line_id)),
            ("test runs with their answers", select(func.count()).where(RunRow.line_id == line_id)),
            (
                "answers that people judged",
                select(func.count(LabelRow.passed)).where(LabelRow.test_set_id.in_(of_the_line)),
            ),
            (
                "decisions about releases",
                select(func.count()).select_from(GateRow).where(GateRow.line_id == line_id),
            ),
        )
        with self._read() as db:
            counts = [(kind, db.scalar(query) or 0) for kind, query in counted]
        return [LineHolding(kind=kind, count=count) for kind, count in counts if count]

    def delete_line(self, line_id: str) -> None:
        """The cases, answers, grades and labels go with the test sets. The entries in the
        activity log stay, and they hold no text of a case."""
        with self._read() as db:
            test_sets = db.scalars(select(TestSetRow.id).where(TestSetRow.line_id == line_id)).all()
        for test_set_id in test_sets:
            self._datasets.forget_test_set(test_set_id)
        of_the_line: tuple[type[Base], ...] = (
            GateRow,
            PolicyRow,
            LineSettingsRow,
            LeakTestRow,
            LeakExceptionRow,
            RunRow,
            TestSetRow,
        )
        with self._session() as db:
            for table in of_the_line:
                db.execute(delete(table).where(table.__table__.c.line_id == line_id))

    # --- The project ---

    def project_blockers(self, project_id: str, action: LineAction) -> Sequence[LineBlocker]:
        return ()

    def project_holdings(self, project_id: str) -> Sequence[LineHolding]:
        query = select(func.count()).where(GraderPackageRow.project_id == project_id)
        with self._read() as db:
            count = db.scalar(query) or 0
        return [LineHolding(kind="own graders", count=count)] if count else []

    def delete_project(self, project_id: str) -> None:
        with self._session() as db:
            db.execute(delete(GraderPackageRow).where(GraderPackageRow.project_id == project_id))


def _label(row: RunRow) -> str:
    return str(row.subject.get("label") or "a model")
