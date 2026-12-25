"""Deletes traces: a person takes the yes back, their time is over, or a person decides so.

What a legal hold protects stays until the hold ends. Until then nobody gets to see it.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import ColumnElement, and_, delete, func, or_, select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.security import THE_APP, Actor
from nx_engine.contracts.traces import TOPIC_TRACES_REMOVED, TraceNotFoundError, Withdrawal
from nx_engine.modules.traces.marks import forget_conversations, forget_project
from nx_engine.modules.traces.models import (
    BetterRow,
    CaptureRow,
    ConversationRow,
    FeedbackRow,
    FollowUpRow,
    GradeRow,
    GroupingRow,
    ImportRow,
    LeftInDatasetRow,
    LeftOutRow,
    RewriteRow,
    SampleRow,
    SenderRow,
    ThemeCaseRow,
    ThemeRow,
    TraceRow,
    VectorRow,
    ViewRow,
)
from nx_engine.modules.traces.ports import Ports

_OF_A_PROJECT = (
    CaptureRow,
    LeftOutRow,
    ImportRow,
    ViewRow,
    SampleRow,
    FeedbackRow,
    SenderRow,
    BetterRow,
    RewriteRow,
    LeftInDatasetRow,
    GradeRow,
    VectorRow,
    GroupingRow,
    ThemeRow,
    ThemeCaseRow,
    FollowUpRow,
)
_AT_ONCE = 500
"""Traces that are deleted in one step, so that nobody waits long for the database."""


def is_shown(now: datetime) -> ColumnElement[bool]:
    """Nobody gets a trace whose time is over, also when the clean-up has not come yet."""
    return and_(TraceRow.keep_until > now, TraceRow.withdrawn_at.is_(None))


class Forgetting:
    def __init__(self, ports: Ports) -> None:
        self._ports = ports

    def withdraw(self, withdrawal: Withdrawal) -> int:
        """Everything of this person, or of this conversation. Gives how many traces it were."""
        whose: list[ColumnElement[bool]] = []
        if withdrawal.user_digest:
            whose.append(TraceRow.user_digest == withdrawal.user_digest)
        if withdrawal.conversation_digest:
            conversation = select(ConversationRow.id).where(
                ConversationRow.agent_id == withdrawal.agent_id,
                ConversationRow.key == f"gateway/{withdrawal.conversation_digest}",
            )
            whose.append(TraceRow.conversation_id.in_(conversation))
        if not whose:
            return 0
        which = and_(TraceRow.agent_id == withdrawal.agent_id, or_(*whose))
        return self.remove(which, "traces.withdrawn", withdrawal.project_id)

    def remove(
        self,
        which: ColumnElement[bool],
        action: str,
        project_id: str,
        *,
        actor: Actor | None = THE_APP,
    ) -> int:
        """Deletes these traces of a project now, or hides them while a legal hold protects them."""
        mine = and_(TraceRow.project_id == project_id, which)
        is_held = project_id in self._ports.security.retention.held_projects()
        with self._ports.session() as session:
            if is_held:
                found = session.execute(
                    update(TraceRow)
                    .where(mine, TraceRow.withdrawn_at.is_(None))
                    .values(withdrawn_at=self._ports.now())
                )
                count: int = found.rowcount  # type: ignore[attr-defined]
            else:
                count = _delete(session, mine, self._ports.now())
            if count:
                self._ports.security.audit.record(
                    action,
                    "project",
                    project_id,
                    {"trace_count": count, "waits_for_hold": is_held},
                    project_id=project_id,
                    actor=actor,
                    session=session,
                )
        if count:
            self._say_removed(project_id, count)
        return count

    def delete_one(self, trace_id: str) -> None:
        with self._ports.read_session() as session:
            row = session.scalar(
                select(TraceRow).where(TraceRow.id == trace_id, is_shown(self._ports.now()))
            )
            if row is None:
                raise TraceNotFoundError("This trace is not here any more.")
            project_id = row.project_id
        self.remove(TraceRow.id == trace_id, "traces.deleted", project_id, actor=None)

    def clean_up(self) -> int:
        """Deletes what is over, except where a legal hold protects something."""
        now = self._ports.now()
        over = or_(TraceRow.keep_until <= now, TraceRow.withdrawn_at.is_not(None))
        held = list(self._ports.security.retention.held_projects())
        due = and_(over, TraceRow.project_id.not_in(held)) if held else over
        total: Counter[str] = Counter()
        while True:
            with self._ports.session() as session:
                rows = session.execute(
                    select(TraceRow.id, TraceRow.project_id).where(due).limit(_AT_ONCE)
                ).all()
                if not rows:
                    break
                _delete(session, TraceRow.id.in_([row.id for row in rows]), now)
                count = Counter(row.project_id for row in rows)
                for project_id, number in count.items():
                    self._ports.security.audit.record(
                        "traces.time_over",
                        "project",
                        project_id,
                        {"trace_count": number},
                        project_id=project_id,
                        actor=THE_APP,
                        session=session,
                    )
            total += count
        for project_id, number in total.items():
            self._say_removed(project_id, number)
        return total.total()

    def days(self, project_id: str, until: datetime) -> Iterator[tuple[date, int]]:
        """The days with traces that end before ``until``, for the time limits of `security`."""
        last = _start_of(until.astimezone(UTC).date())
        since = datetime(1970, 1, 1, tzinfo=UTC)
        next_one = select(func.min(TraceRow.at)).where(TraceRow.project_id == project_id)
        while True:
            with self._ports.read_session() as session:
                at = session.scalar(next_one.where(TraceRow.at >= since, TraceRow.at < last))
            if at is None:
                return
            day = at.astimezone(UTC).date()
            yield day, self.count_day(project_id, day)
            since = _start_of(day) + timedelta(days=1)

    def count_day(self, project_id: str, day: date) -> int:
        with self._ports.read_session() as session:
            return (
                session.scalar(
                    select(func.count()).select_from(TraceRow).where(_on(project_id, day))
                )
                or 0
            )

    def delete_day(self, project_id: str, day: date) -> None:
        with self._ports.session() as session:
            count = _delete(session, _on(project_id, day), self._ports.now())
            if count:
                self._ports.security.audit.record(
                    "traces.time_over",
                    "project",
                    project_id,
                    {"trace_count": count, "day": day.isoformat()},
                    project_id=project_id,
                    actor=THE_APP,
                    session=session,
                )
        if count:
            self._say_removed(project_id, count)

    def delete_project(self, project_id: str) -> None:
        with self._ports.session() as session:
            count = _delete(session, TraceRow.project_id == project_id, self._ports.now())
            forget_project(session, project_id)
            for table in _OF_A_PROJECT:
                session.execute(delete(table).where(table.project_id == project_id))
            if count:
                self._ports.security.audit.record(
                    "traces.project_data_deleted",
                    "project",
                    project_id,
                    {"trace_count": count},
                    project_id=project_id,
                    actor=THE_APP,
                    session=session,
                )

    def _say_removed(self, project_id: str, count: int) -> None:
        self._ports.publish(TOPIC_TRACES_REMOVED, {"project_id": project_id, "count": count})


def _start_of(day: date) -> datetime:
    return datetime.combine(day, time(), UTC)


def _on(project_id: str, day: date) -> ColumnElement[bool]:
    start = _start_of(day)
    return and_(
        TraceRow.project_id == project_id,
        TraceRow.at >= start,
        TraceRow.at < start + timedelta(days=1),
    )


def _has_feedback() -> ColumnElement[bool]:
    return (
        select(FeedbackRow.id)
        .where(
            FeedbackRow.project_id == SenderRow.project_id,
            or_(FeedbackRow.giver == SenderRow.digest, FeedbackRow.key == SenderRow.digest),
        )
        .exists()
    )


def _note_datasets(session: Session, which: ColumnElement[bool], now: datetime) -> None:
    """Rows of these traces stay in the datasets, and a person has to hear of it."""
    columns = (BetterRow.project_id, BetterRow.dataset_version_id, BetterRow.dataset_name)
    found = select(*columns, func.count()).where(which, columns[1].is_not(None)).group_by(*columns)
    for project_id, version_id, name, count in session.execute(found).all():
        row = session.get(LeftInDatasetRow, (project_id, version_id))
        if row is None:
            row = LeftInDatasetRow(
                project_id=project_id, dataset_version_id=version_id, traces=0, last_at=now
            )
            session.add(row)
        row.dataset_name, row.traces, row.last_at = name or "", row.traces + count, now


def _delete(session: Session, which: ColumnElement[bool], now: datetime) -> int:
    conversations = set(session.scalars(select(TraceRow.conversation_id).where(which).distinct()))
    # What people said about them can quote them.
    ids_of_them = select(TraceRow.id).where(which)
    _note_datasets(session, BetterRow.trace_id.in_(ids_of_them), now)
    session.execute(delete(BetterRow).where(BetterRow.trace_id.in_(ids_of_them)))
    for table in (GradeRow, VectorRow, ThemeCaseRow):
        session.execute(delete(table).where(table.trace_id.in_(ids_of_them)))
    said = session.execute(delete(FeedbackRow).where(FeedbackRow.trace_id.in_(ids_of_them)))
    if said.rowcount:  # type: ignore[attr-defined]
        session.execute(delete(SenderRow).where(~_has_feedback()))
    count: int = session.execute(delete(TraceRow).where(which)).rowcount  # type: ignore[attr-defined]
    ids = sorted(conversations)
    for start in range(0, len(ids), _AT_ONCE):
        some = ids[start : start + _AT_ONCE]
        still = select(TraceRow.conversation_id).where(TraceRow.conversation_id.in_(some))
        empty = and_(ConversationRow.id.in_(some), ConversationRow.id.not_in(still))
        forget_conversations(session, empty)
    return count
