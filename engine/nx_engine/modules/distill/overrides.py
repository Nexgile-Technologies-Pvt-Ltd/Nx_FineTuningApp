"""A named person goes on although the test of teacher and student says no.

The same rules hold as for a "no" of the fit check (FIT-12): a name, a reason, a last day at most
90 days away, and it stays on the record. When the last day is over, the test stops new runs
again. A run that is under way is not stopped.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.distill import DistillError, DistilOverride, DistilTestOutcome
from nx_engine.contracts.fit import MAX_OVERRIDE_DAYS, OverrideReason
from nx_engine.contracts.security import Security
from nx_engine.core import db, registry
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now

from .models import OverrideRow, RunRow
from .several import key_of


class Overrides:
    def __init__(self, now: Callable[[], datetime] = utc_now) -> None:
        self.now = now

    def today(self) -> date:
        return self.now().astimezone(UTC).date()

    def check(self, approver: str, reason: str, ends_on: date) -> None:
        if not approver.strip():
            raise DistillError(
                "An override needs the name of the person who answers for it.",
                code="distill.override_name_needed",
                next_step="Enter the name.",
            )
        if not reason.strip():
            raise DistillError(
                "An override needs a reason, because others will read it later.",
                code="distill.override_reason_needed",
                next_step="Write why this distillation is worth it in spite of the test.",
            )
        today = self.today()
        last = today + timedelta(days=MAX_OVERRIDE_DAYS)
        if not today <= ends_on <= last:
            raise DistillError(
                f"The last day has to be from {today} to {last}, and this one is {ends_on}.",
                code="distill.override_end_invalid",
                next_step=f"Choose a day in the next {MAX_OVERRIDE_DAYS} days. It can be renewed "
                "later.",
            )

    def record(
        self,
        run: RunRow,
        overrules: DistilTestOutcome,
        *,
        approver: str,
        kind: OverrideReason,
        reason: str,
        ends_on: date,
    ) -> DistilOverride:
        """Save it. It takes the place of an earlier one for the same two models."""
        self.check(approver, reason, ends_on)
        with db.session() as session:
            self._close(
                session, run.line_id, key_of(run), run.student_id, "A newer one took its place."
            )
            row = OverrideRow(
                id=new_id(),
                project_id=run.project_id,
                line_id=run.line_id,
                run_id=run.id,
                teacher_id=key_of(run),
                student_id=run.student_id,
                overrules=overrules.value,
                approver=approver.strip(),
                kind=kind.value,
                reason=reason.strip(),
                created_at=self.now(),
                ends_on=ends_on,
            )
            session.add(row)
            registry.get(Security).audit.record(
                "distill.override_recorded",
                "distill_override",
                row.id,
                {
                    "line_id": run.line_id,
                    "run_id": run.id,
                    "overrules": overrules.value,
                    "kind": kind.value,
                    "approver": " ".join(approver.split())[:200],
                    "ends_on": ends_on.isoformat(),
                },
                project_id=run.project_id,
                session=session,
            )
            session.flush()
            return _read(row)

    def end(self, override_id: str, because: str) -> DistilOverride:
        """End one before its last day."""
        because = because.strip()
        if not because:
            raise DistillError(
                "Ending an override needs a reason.",
                code="distill.override_reason_needed",
                next_step="Write why it no longer counts.",
            )
        with db.session() as session:
            row = session.get(OverrideRow, override_id)
            if row is None:
                raise DistillError(
                    "This override does not exist.",
                    code="distill.override_not_found",
                    status=404,
                    next_step="Open the distillation and look at who overruled its test.",
                )
            if not self.counts(_read(row)):
                raise DistillError(
                    "This override has already ended.",
                    code="distill.override_over",
                    status=409,
                    next_step="Nothing has to be done.",
                )
            self._close(session, row.line_id, row.teacher_id, row.student_id, because)
            return _read(row)

    def no_longer_needed(self, run: RunRow) -> None:
        """The test says yes now, so an earlier decision against it is closed."""
        with db.session() as session:
            self._close(
                session,
                run.line_id,
                key_of(run),
                run.student_id,
                "A later test found that the teacher is clearly better.",
            )

    def _close(
        self, session: Session, line_id: str, teacher_id: str, student_id: str, because: str
    ) -> None:
        open_ones = sa.select(OverrideRow).where(
            OverrideRow.line_id == line_id,
            OverrideRow.teacher_id == teacher_id,
            OverrideRow.student_id == student_id,
            OverrideRow.closed_at.is_(None),
            OverrideRow.ends_on >= self.today(),
        )
        for row in session.scalars(open_ones):
            row.closed_at = self.now()
            row.closed_because = because
            registry.get(Security).audit.record(
                "distill.override_closed",
                "distill_override",
                row.id,
                {"line_id": line_id, "because": because[:300]},
                project_id=row.project_id,
                session=session,
            )
        session.flush()

    def get(self, override_id: str) -> DistilOverride | None:
        with db.read_session() as session:
            row = session.get(OverrideRow, override_id)
            return None if row is None else _read(row)

    def of_line(self, line_id: str) -> Sequence[DistilOverride]:
        """The newest first."""
        query = sa.select(OverrideRow).where(OverrideRow.line_id == line_id)
        with db.read_session() as session:
            return [_read(row) for row in session.scalars(query.order_by(OverrideRow.id.desc()))]

    def active(self, line_id: str, teacher_id: str, student_id: str) -> DistilOverride | None:
        return next(
            (
                one
                for one in self.of_line(line_id)
                if (one.teacher_id, one.student_id) == (teacher_id, student_id) and self.counts(one)
            ),
            None,
        )

    def counts(self, override: DistilOverride) -> bool:
        return override.closed_at is None and override.ends_on >= self.today()


def _read(row: OverrideRow) -> DistilOverride:
    return DistilOverride(
        id=row.id,
        line_id=row.line_id,
        run_id=row.run_id,
        teacher_id=row.teacher_id,
        student_id=row.student_id,
        overrules=DistilTestOutcome(row.overrules),
        approver=row.approver,
        kind=OverrideReason(row.kind),
        reason=row.reason,
        created_at=row.created_at,
        ends_on=row.ends_on,
        closed_at=row.closed_at,
        closed_because=row.closed_because,
    )
