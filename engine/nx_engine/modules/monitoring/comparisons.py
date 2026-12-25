"""What the two comparisons of the live traffic share: whole days, starts and points."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from pydantic import TypeAdapter
from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.cost import Cost
from nx_engine.contracts.monitoring import (
    TOPIC_TRAFFIC,
    LiveSampleSettings,
    PointState,
    TrafficKind,
    TrafficPoint,
    TrafficStart,
)
from nx_engine.contracts.projects import ModelLine, Projects
from nx_engine.contracts.registry import Registry, VersionStatus
from nx_engine.contracts.router import Router
from nx_engine.contracts.security import THE_APP, Audit, AuditCategory
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.monitoring.errors import detail_of
from nx_engine.modules.monitoring.models import TrafficPointRow, TrafficRow, TrafficStartRow
from nx_engine.modules.monitoring.ports import (
    Clock,
    LiveScoring,
    LiveTraces,
    OpenSession,
    Publish,
    one_line,
)
from nx_engine.modules.monitoring.traffic import DAY, LONGEST

_log = logging.getLogger(__name__)

WAIT_FOR_LOG = timedelta(hours=1)
"""The gateway may store the last requests of a day a little later (proposed)."""
ANSWERS_USERS = (VersionStatus.LIVE, VersionStatus.CANARY)
_POINT = TypeAdapter(TrafficPoint)
_SETTINGS = TypeAdapter(LiveSampleSettings)


class StartCause(StrEnum):
    """Why a comparison began. The timeline of `projects` reads it from the activity log, because
    results before and after another judge or reference cannot be compared."""

    FIRST = "first"
    JUDGE = "judge"
    REFERENCE = "reference"
    BETTER = "better"
    """A new version is clearly better, with the same judge and reference."""
    BY_HAND = "by_hand"


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveParts:
    session: OpenSession
    read_session: OpenSession
    projects: Projects
    registry: Registry
    router: Router
    traces: LiveTraces
    scoring: LiveScoring
    cost: Cost
    audit: Audit
    publish: Publish
    clock: Clock = utc_now


@dataclass(frozen=True, slots=True)
class Stop:
    """Why nothing can be scored now."""

    reason: str
    next_step: str


def last_whole_day(now: datetime) -> datetime:
    """The end of the newest day that is over."""
    return day_of(now - WAIT_FOR_LOG)


def day_of(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


def days_between(first: datetime, end: datetime) -> Iterator[datetime]:
    while first < end:
        yield first
        first += DAY


def open_start(session: Session, line_id: str, kind: TrafficKind) -> TrafficStartRow | None:
    return session.scalars(
        select(TrafficStartRow).where(
            TrafficStartRow.line_id == line_id,
            TrafficStartRow.kind == kind,
            TrafficStartRow.ended_at.is_(None),
        )
    ).first()


def point_row(
    session: Session, line_id: str, kind: TrafficKind, version_id: str, until: datetime
) -> TrafficPointRow | None:
    return session.scalars(
        select(TrafficPointRow).where(
            TrafficPointRow.line_id == line_id,
            TrafficPointRow.kind == kind,
            TrafficPointRow.version_id == version_id,
            TrafficPointRow.until == until,
        )
    ).first()


def newest_point(
    session: Session, line_id: str, kind: TrafficKind, version_id: str
) -> TrafficPoint | None:
    row = session.scalars(
        select(TrafficPointRow)
        .where(
            TrafficPointRow.line_id == line_id,
            TrafficPointRow.kind == kind,
            TrafficPointRow.version_id == version_id,
        )
        .order_by(TrafficPointRow.until.desc())
        .limit(1)
    ).first()
    return None if row is None else _POINT.validate_python(row.point)


class Comparisons:
    """Keeps the starts and the points of both comparisons."""

    def __init__(self, parts: LiveParts) -> None:
        self._parts = parts

    def row(self, session: Session, line: ModelLine) -> TrafficRow:
        row = session.get(TrafficRow, line.id)
        if row is None:
            row = TrafficRow(
                line_id=line.id,
                project_id=line.project_id,
                settings=_SETTINGS.dump_python(LiveSampleSettings(), mode="json"),
                read_until=None,
                drawn_until=None,
            )
            session.add(row)
            session.flush()
        return row

    def new_start(
        self,
        session: Session,
        line_id: str,
        kind: TrafficKind,
        since: datetime,
        reason: str,
        cause: StartCause,
    ) -> TrafficStartRow:
        row = TrafficStartRow(
            id=new_id(),
            line_id=line_id,
            kind=kind,
            since=since,
            size=0,
            good=0,
            questions=0,
            counts={},
            reason=reason,
        )
        session.add(row)
        session.flush()
        self._parts.audit.record(
            "monitoring.comparison_started",
            "model_line",
            line_id,
            {
                "kind": kind.value,
                "since": since.isoformat(),
                "reason": one_line(reason),
                "cause": cause.value,
            },
            category=AuditCategory.TEST,
            actor=THE_APP,
            session=session,
        )
        return row

    def keep_point(self, session: Session, line_id: str, point: TrafficPoint) -> None:
        version_id = point.version_id or ""
        row = point_row(session, line_id, point.kind, version_id, point.until)
        if row is None:
            row = TrafficPointRow(
                id=new_id(),
                line_id=line_id,
                kind=point.kind,
                version_id=version_id,
                until=point.until,
            )
            session.add(row)
        row.point = _POINT.dump_python(point, mode="json")
        session.flush()
        self._parts.publish(TOPIC_TRAFFIC, {"line_id": line_id})

    def points(
        self, line_id: str, kind: TrafficKind, *, version_id: str | None, limit: int
    ) -> list[TrafficPoint]:
        query = (
            select(TrafficPointRow)
            .where(TrafficPointRow.line_id == line_id, TrafficPointRow.kind == kind)
            .order_by(TrafficPointRow.until.desc(), TrafficPointRow.id.desc())
            .limit(limit)
        )
        if version_id is not None:
            query = query.where(TrafficPointRow.version_id == version_id)
        with self._parts.read_session() as session:
            return [_POINT.validate_python(row.point) for row in session.scalars(query)]


def too_little(point: TrafficPoint, what: str, enough: int, *, is_measured: bool) -> TrafficPoint:
    if is_measured:
        reason = f"Only {point.size:,} {what} in the last {LONGEST} days. It takes {enough}."
        return replace(point, state=PointState.NOT_ENOUGH_DATA, reason=reason)
    reason = (
        f"The start is being measured: {point.size:,} {what} so far. It takes whole weeks with "
        f"{enough} together."
    )
    return replace(point, reason=reason)


def start_is_measured(width: int, size: int, what: str) -> str:
    return (
        f"These {width} days with {size:,} {what} are the start. Later days are compared with them."
    )


def percent(share: float) -> str:
    return f"{share * 100:.0f}%"


def reason_of(
    error: Exception, log: str, line_id: str, next_step: str = "It is tried again in an hour."
) -> Stop:
    detail = detail_of(error)
    if detail is None:
        _log.exception(log, line_id, exc_info=error)
    return Stop(
        str(detail or "The app had an error. The log of the engine has more."),
        str(getattr(error, "next_step", next_step)),
    )


def to_start(row: TrafficStartRow | None) -> TrafficStart | None:
    if row is None:
        return None
    return TrafficStart(
        kind=TrafficKind(row.kind),
        since=row.since,
        until=row.until,
        size=row.size,
        reason=row.reason,
        version_name=row.version_name,
        rate=row.good / row.size if row.size and row.kind == TrafficKind.QUALITY else None,
        reference_name=row.reference_name,
        judge_name=row.judge_name,
    )
