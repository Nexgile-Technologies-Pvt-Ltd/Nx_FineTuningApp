"""Alerts: one for each problem, with a count. A problem that ends closes its alert."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pydantic import TypeAdapter
from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.monitoring import (
    TOPIC_ALERT,
    AlertKind,
    AlertNotFoundError,
    CheckFinding,
    WatchAlert,
)
from nx_engine.contracts.security import LOCAL_USER, THE_APP, Actor, Audit, AuditCategory
from nx_engine.core.errors import InvalidError
from nx_engine.core.ids import new_id
from nx_engine.modules.monitoring.models import AlertRow
from nx_engine.modules.monitoring.ports import Clock, OpenSession, Publish, one_line

FINDINGS = TypeAdapter(tuple[CheckFinding, ...])
WORKSPACE = "workspace"
"""The subject of an alert that is not about one version."""
_REMOVAL = "removal:"


@dataclass(frozen=True, slots=True, kw_only=True)
class Problem:
    kind: AlertKind
    title: str
    detail: str
    next_step: str
    findings: tuple[CheckFinding, ...] = ()
    line_id: str | None = None
    version_id: str | None = None
    check_id: str | None = None
    removal_id: str | None = None

    @property
    def subject(self) -> str:
        if self.removal_id is not None:
            return f"{_REMOVAL}{self.removal_id}"
        return self.version_id or self.line_id or WORKSPACE


class Alerts:
    def __init__(
        self,
        *,
        session: OpenSession,
        read_session: OpenSession,
        audit: Audit,
        publish: Publish,
        clock: Clock,
    ) -> None:
        self._session = session
        self._read = read_session
        self._audit = audit
        self._publish = publish
        self._clock = clock

    def raise_alert(self, problem: Problem) -> WatchAlert:
        """Opens an alert, or counts the one that is open. It is shown again by the
        operating system only when something new was found."""
        now = self._clock()
        with self._session() as session:
            row = _open_row(session, problem.subject, problem.kind)
            keys = {it.key for it in problem.findings}
            is_new = row is None or not keys <= {it["key"] for it in row.findings}
            if row is None:
                row = AlertRow(
                    id=new_id(),
                    subject=problem.subject,
                    kind=problem.kind,
                    line_id=problem.line_id,
                    version_id=problem.version_id,
                    count=0,
                    first_at=now,
                    shown_at=None,
                    closed_at=None,
                    closed_by=None,
                    close_reason=None,
                )
                session.add(row)
                action = "monitoring.alert_opened"
            else:
                action = "monitoring.alert_repeated"
            row.count += 1
            row.last_at = now
            row.check_id = problem.check_id
            row.title, row.detail, row.next_step = problem.title, problem.detail, problem.next_step
            row.findings = FINDINGS.dump_python(problem.findings, mode="json")
            if is_new:
                row.shown_at = None
            session.flush()
            self._record(session, action, row, THE_APP)
            if is_new:
                self._tell(row)
            return to_alert(row)

    def end(self, subject: str, kinds: Sequence[AlertKind], reason: str) -> None:
        """The problem is gone. Without an open alert this does nothing."""
        with self._read() as session:
            found = [row.id for kind in kinds if (row := _open_row(session, subject, kind))]
        for alert_id in found:
            self.close(alert_id, reason=reason, actor=THE_APP)

    def close(self, alert_id: str, *, reason: str, actor: Actor = LOCAL_USER) -> WatchAlert:
        """When the problem comes up again after this, it makes a new alert."""
        if not reason.strip():
            raise InvalidError(
                "An alert is closed with a reason.", next_step="Write what you found or did."
            )
        with self._session() as session:
            row = session.get(AlertRow, alert_id)
            if row is None:
                raise AlertNotFoundError
            if row.closed_at is None:
                row.closed_at = self._clock()
                row.closed_by = actor.name
                row.close_reason = reason.strip()
                self._record(session, "monitoring.alert_closed", row, actor)
                self._tell(row)
            return to_alert(row)

    def get(self, alert_id: str) -> WatchAlert:
        with self._read() as session:
            row = session.get(AlertRow, alert_id)
        if row is None:
            raise AlertNotFoundError
        return to_alert(row)

    def list_alerts(self, *, line_id: str | None, only_open: bool, limit: int) -> list[WatchAlert]:
        query = select(AlertRow).order_by(AlertRow.last_at.desc(), AlertRow.id.desc()).limit(limit)
        if line_id is not None:
            query = query.where(AlertRow.line_id == line_id)
        if only_open:
            query = query.where(AlertRow.closed_at.is_(None))
        with self._read() as session:
            return [to_alert(row) for row in session.scalars(query)]

    def not_shown(self) -> list[WatchAlert]:
        """Open alerts that the operating system has not shown yet, the oldest first."""
        query = (
            select(AlertRow)
            .where(AlertRow.closed_at.is_(None), AlertRow.shown_at.is_(None))
            .order_by(AlertRow.id)
        )
        with self._read() as session:
            return [to_alert(row) for row in session.scalars(query)]

    def mark_shown(self, alert_ids: Sequence[str]) -> None:
        now = self._clock()
        with self._session() as session:
            for row in session.scalars(select(AlertRow).where(AlertRow.id.in_(alert_ids))):
                row.shown_at = now

    def _tell(self, row: AlertRow) -> None:
        self._publish(
            TOPIC_ALERT,
            {
                "alert_id": row.id,
                "kind": row.kind,
                "line_id": row.line_id,
                "state": "open" if row.closed_at is None else "closed",
            },
        )

    def _record(self, session: Session, action: str, row: AlertRow, actor: Actor) -> None:
        details: Mapping[str, str | int | None] = {
            "kind": row.kind,
            "title": one_line(row.title),
            "count": row.count,
            "line_id": row.line_id,
            "version_id": row.version_id,
            "reason": None if row.close_reason is None else one_line(row.close_reason),
        }
        self._audit.record(
            action,
            "alert",
            row.id,
            dict(details),
            category=AuditCategory.SYSTEM,
            actor=actor,
            session=session,
        )


def _open_row(session: Session, subject: str, kind: AlertKind) -> AlertRow | None:
    return session.scalars(
        select(AlertRow).where(
            AlertRow.subject == subject, AlertRow.kind == kind, AlertRow.closed_at.is_(None)
        )
    ).first()


def to_alert(row: AlertRow) -> WatchAlert:
    return WatchAlert(
        id=row.id,
        kind=AlertKind(row.kind),
        title=row.title,
        detail=row.detail,
        next_step=row.next_step,
        findings=FINDINGS.validate_python(row.findings),
        line_id=row.line_id,
        version_id=row.version_id,
        check_id=row.check_id,
        count=row.count,
        first_at=row.first_at,
        last_at=row.last_at,
        is_open=row.closed_at is None,
        closed_at=row.closed_at,
        closed_by=row.closed_by,
        close_reason=row.close_reason,
        removal_id=(
            row.subject.removeprefix(_REMOVAL) if row.subject.startswith(_REMOVAL) else None
        ),
    )
