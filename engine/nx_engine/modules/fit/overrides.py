"""A named person overrules a "no", with a reason and an end date (FIT-6, FIT-12)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.fit import (
    MAX_OVERRIDE_DAYS,
    OVERRIDE_CHANGED,
    FitError,
    Override,
    OverrideReason,
    Verdict,
)
from nx_engine.contracts.security import Actor, Audit
from nx_engine.core import db, events

from .models import OverrideRow

REASON_WORDS = {
    OverrideReason.PRIVACY: "privacy",
    OverrideReason.SPEED: "speed",
    OverrideReason.CONTROL: "control",
    OverrideReason.COST: "cost",
    OverrideReason.OTHER: "another reason",
}

_ANSWER_CHANGED = "The answer changed: "


class Overrides:
    def __init__(
        self, audit: Audit, now: Callable[[], datetime], new_id: Callable[[], str]
    ) -> None:
        self._audit = audit
        self._now = now
        self._new_id = new_id

    def today(self) -> date:
        return self._now().astimezone(UTC).date()

    def check(self, approver: str, reason: str, ends_on: date) -> None:
        if not approver.strip():
            raise FitError(
                "override_name_needed",
                "An override needs the name of the person who answers for it.",
                "Enter the name.",
            )
        if not reason.strip():
            raise FitError(
                "override_reason_needed",
                "An override needs a reason, because others will read it later.",
                "Write why this task is worth tuning in spite of the “no”.",
            )
        today = self.today()
        last = today + timedelta(days=MAX_OVERRIDE_DAYS)
        if not today <= ends_on <= last:
            raise FitError(
                "override_end_invalid",
                f"The last day has to be from {today} to {last}, and this one is {ends_on}.",
                f"Choose a day in the next {MAX_OVERRIDE_DAYS} days. It can be renewed later.",
            )

    def record(
        self,
        *,
        project_id: str,
        line_id: str,
        overrules: Verdict,
        verdict_id: str | None,
        estimate_id: str | None,
        approver: str,
        kind: OverrideReason,
        reason: str,
        ends_on: date,
    ) -> Override:
        """Save it. It takes the place of an earlier one, which stays on the record."""
        self.check(approver, reason, ends_on)
        now = self._now()
        with db.session() as session:
            self._close(session, line_id, "A newer override took its place.", now)
            row = OverrideRow(
                id=self._new_id(),
                project_id=project_id,
                line_id=line_id,
                verdict_id=verdict_id,
                estimate_id=estimate_id,
                overrules=overrules,
                approver=approver.strip(),
                kind=kind,
                reason=reason.strip(),
                created_at=now,
                ends_on=ends_on,
            )
            session.add(row)
            self._audit.record(
                "fit.override_recorded",
                "fit_override",
                row.id,
                {
                    "line_id": line_id,
                    "overrules": overrules.value,
                    "kind": kind.value,
                    "approver": " ".join(approver.split())[:200],
                    "ends_on": ends_on.isoformat(),
                },
                project_id=project_id,
                session=session,
            )
            session.flush()
            _tell(row)
            return _read(row)

    def close(self, override_id: str, because: str) -> Override:
        """End it before its last day."""
        because = because.strip()
        if not because:
            raise FitError(
                "override_reason_needed",
                "Ending an override needs a reason.",
                "Write why it no longer counts.",
            )
        with db.session() as session:
            row = session.get(OverrideRow, override_id)
            if row is None:
                raise FitError(
                    "override_not_found",
                    "This override does not exist.",
                    "Open the fit check of the model line and look at its overrides.",
                    status=404,
                )
            if row.closed_at is not None or row.ends_on < self.today():
                raise FitError(
                    "override_over",
                    "This override has already ended.",
                    "Record a new one if somebody still wants to go on.",
                    status=409,
                )
            self._close(session, row.line_id, because, self._now())
            return _read(row)

    def close_answered(
        self, session: Session, line_id: str, answer: str, actor: Actor | None = None
    ) -> None:
        """An override counts against one answer. When the answer changes, it is over."""
        self._close(session, line_id, _ANSWER_CHANGED + answer, self._now(), actor)

    @staticmethod
    def was_ended_by_a_person(override: Override) -> bool:
        because = override.closed_because
        return because is not None and not because.startswith(_ANSWER_CHANGED)

    def _close(
        self,
        session: Session,
        line_id: str,
        because: str,
        now: datetime,
        actor: Actor | None = None,
    ) -> None:
        open_ones = select(OverrideRow).where(
            OverrideRow.line_id == line_id,
            OverrideRow.closed_at.is_(None),
            OverrideRow.ends_on >= self.today(),
        )
        for row in session.scalars(open_ones):
            row.closed_at = now
            row.closed_because = because
            self._audit.record(
                "fit.override_closed",
                "fit_override",
                row.id,
                {"line_id": line_id, "because": because[:300]},
                project_id=row.project_id,
                actor=actor,
                session=session,
            )
            _tell(row)
        session.flush()

    def of_line(self, line_id: str) -> tuple[Override, ...]:
        query = select(OverrideRow).where(OverrideRow.line_id == line_id)
        with db.read_session() as session:
            rows = session.scalars(query.order_by(OverrideRow.id.desc())).all()
        return tuple(_read(row) for row in rows)

    def active(self, line_id: str) -> Override | None:
        return next((one for one in self.of_line(line_id) if self.counts(one)), None)

    def active_in(self, project_id: str) -> dict[str, Override]:
        """The ones that count now, by the ID of their line."""
        query = select(OverrideRow).where(
            OverrideRow.project_id == project_id,
            OverrideRow.closed_at.is_(None),
            OverrideRow.ends_on >= self.today(),
        )
        with db.read_session() as session:
            rows = session.scalars(query.order_by(OverrideRow.id)).all()
        return {row.line_id: _read(row) for row in rows}

    def counts(self, override: Override) -> bool:
        return override.closed_at is None and override.ends_on >= self.today()


def _tell(row: OverrideRow) -> None:
    events.publish(OVERRIDE_CHANGED, {"line_id": row.line_id, "override_id": row.id})


def _read(row: OverrideRow) -> Override:
    return Override(
        id=row.id,
        line_id=row.line_id,
        overrules=Verdict(row.overrules),
        verdict_id=row.verdict_id,
        estimate_id=row.estimate_id,
        approver=row.approver,
        kind=OverrideReason(row.kind),
        reason=row.reason,
        created_at=row.created_at,
        ends_on=row.ends_on,
        closed_at=row.closed_at,
        closed_because=row.closed_because,
    )
