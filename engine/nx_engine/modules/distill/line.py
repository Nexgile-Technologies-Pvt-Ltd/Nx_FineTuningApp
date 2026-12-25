"""What `distill` says about a model line: what stops an archive or a delete, and what it keeps.

The state of the stage "Train" comes from `training`, which trains the students as well."""

from __future__ import annotations

from collections.abc import Callable, Sequence

import sqlalchemy as sa

from nx_engine.contracts.distill import DistilState
from nx_engine.contracts.projects import (
    LineAction,
    LineBlocker,
    LineHolding,
    Stage,
    StageStatus,
)
from nx_engine.core import db

from .models import OverrideRow, PromptSetRow, RunRow


class DistillationsOfALine:
    """The `LineParticipant` of this module."""

    module = "distill"
    stages: Sequence[Stage] = ()

    def __init__(self, rows: Callable[[str], Sequence[RunRow]]) -> None:
        self._rows = rows

    def stage_status(self, line_id: str, stage: Stage) -> StageStatus:
        raise LookupError("`distill` answers for no stage")

    def blockers(self, line_id: str, action: LineAction) -> Sequence[LineBlocker]:
        return [
            LineBlocker(
                reason=f"The distillation “{row.name}” has not ended.",
                next_step="Wait until it has ended, or cancel it.",
                job_id=row.id,
            )
            for row in self._rows(line_id)
            if not DistilState(row.state).is_final
        ]

    def holdings(self, line_id: str) -> Sequence[LineHolding]:
        with db.read_session() as session:
            sets = session.scalar(sa.select(sa.func.count()).where(PromptSetRow.line_id == line_id))
        found = (("distillations", len(self._rows(line_id))), ("prompt sets", sets or 0))
        return [LineHolding(kind=kind, count=count) for kind, count in found if count]

    def delete_line(self, line_id: str) -> None:
        """The runs, the prompts and the overrides. The entries in the activity log and the ledger stay."""
        with db.session() as session:
            session.execute(sa.delete(RunRow).where(RunRow.line_id == line_id))
            session.execute(sa.delete(OverrideRow).where(OverrideRow.line_id == line_id))
            session.execute(sa.delete(PromptSetRow).where(PromptSetRow.line_id == line_id))
