"""What `fit` keeps for a model line and for a project, and what goes when one of them is deleted.

The fit check is no stage of a line. It comes before the first one.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from nx_engine.contracts.projects import (
    LineAction,
    LineBlocker,
    LineHolding,
    Stage,
    StageState,
    StageStatus,
)
from nx_engine.core import db

from .models import (
    Base,
    BaselineRow,
    CheckRow,
    ComparisonRow,
    EstimateRow,
    LimitsRow,
    OverrideRow,
    ProbeMarkRow,
    ProbeRow,
    PromptRow,
    ReviewRow,
    UsageImportRow,
    UsageMappingRow,
    UsageModelRow,
    UsageRow,
    VerdictRow,
    WatchRow,
)
from .options.service import ComparisonService
from .usage.service import UsageImportState

type Kept = tuple[type[Base], str]

_OF_A_LINE: tuple[Kept, ...] = (
    (CheckRow, "repeated fit checks"),
    (ReviewRow, "checks whether an answer was right"),
    (BaselineRow, "frozen cost baselines"),
    (VerdictRow, "answers of the fit check"),
    (OverrideRow, "overrides of a “no”"),
    (EstimateRow, "estimates of cost and payback"),
    (ComparisonRow, "tests of cheaper options"),
    (PromptRow, "prompts"),
    (ProbeRow, "probes of what a base model knows"),
    (ProbeMarkRow, ""),
)
#: Those without a name go with the others, and nobody has to be told about them.
_OF_A_PROJECT: tuple[Kept, ...] = (
    (UsageImportRow, "imports of token use"),
    (UsageRow, ""),
    (UsageModelRow, ""),
    (UsageMappingRow, ""),
    (LimitsRow, ""),
    (WatchRow, ""),
)


class FitOfALine:
    """The `LineParticipant` and `ProjectParticipant` of this module."""

    module = "fit"
    stages: Sequence[Stage] = ()

    def __init__(self, comparisons: ComparisonService) -> None:
        self._comparisons = comparisons

    def stage_status(self, line_id: str, stage: Stage) -> StageStatus:
        return StageStatus(
            stage=stage, state=StageState.NOT_AVAILABLE, reason="The fit check is no stage."
        )

    def blockers(self, line_id: str, action: LineAction) -> Sequence[LineBlocker]:
        latest = self._comparisons.latest(line_id)
        if latest is None or not latest.is_running:
            return []
        return [
            LineBlocker(
                reason="The test of the cheaper options is still running.",
                next_step="Wait until it has ended, or stop it on the page “Fit check”.",
            )
        ]

    def holdings(self, line_id: str) -> Sequence[LineHolding]:
        return _count(_OF_A_LINE, "line_id", line_id)

    def delete_line(self, line_id: str) -> None:
        """The entries in the activity log stay."""
        _delete(_OF_A_LINE, "line_id", line_id)

    def project_blockers(self, project_id: str, action: LineAction) -> Sequence[LineBlocker]:
        with db.read_session() as session:
            names = session.scalars(
                sa.select(UsageImportRow.file_name).where(
                    UsageImportRow.project_id == project_id,
                    UsageImportRow.state == UsageImportState.RUNNING,
                )
            ).all()
        return [
            LineBlocker(
                reason=f"The import of “{name}” is still running.",
                next_step="Wait until it has ended, or stop it on the page “Token use”.",
            )
            for name in names
        ]

    def project_holdings(self, project_id: str) -> Sequence[LineHolding]:
        return _count(_OF_A_PROJECT, "project_id", project_id)

    def delete_project(self, project_id: str) -> None:
        _delete(_OF_A_PROJECT, "project_id", project_id)


def _count(kept: Sequence[Kept], column: str, owner_id: str) -> list[LineHolding]:
    with db.read_session() as session:
        counts = [
            (
                kind,
                session.scalar(
                    sa.select(sa.func.count())
                    .select_from(table)
                    .where(table.__table__.c[column] == owner_id)
                ),
            )
            for table, kind in kept
            if kind
        ]
    return [LineHolding(kind=kind, count=count) for kind, count in counts if count]


def _delete(kept: Sequence[Kept], column: str, owner_id: str) -> None:
    with db.session() as session:
        for table, _ in kept:
            session.execute(sa.delete(table).where(table.__table__.c[column] == owner_id))
