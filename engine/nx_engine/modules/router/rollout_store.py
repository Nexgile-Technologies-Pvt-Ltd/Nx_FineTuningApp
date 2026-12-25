"""Where the moves in steps are kept, with what was measured in each step."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any

from nx_gateway.budgets import first_answer
from nx_gateway.settings import Fallback
from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.router import (
    TOPIC_ROLLOUT_CHANGED,
    Result,
    Rollout,
    RolloutConflictError,
    RolloutState,
    RolloutStep,
    RouterNotFoundError,
)
from nx_engine.contracts.security import THE_APP, Actor, AuditCategory, Details
from nx_engine.core.ids import new_id
from nx_engine.modules.router.models import RolloutRow, RolloutStepRow
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.rollout_limits import LimitKind, RolloutLimit
from nx_engine.modules.router.rollout_watch import (
    WatchedLimit,
    add_limits,
    begin_step,
    end_watch,
    limits_of,
    note_request,
)

#: A step is put on hold after this many requests in a row that the new model did not answer.
#: The gateway pauses the model at the same number.
ERRORS_BEFORE_HOLD = Fallback().errors_before_pause

#: The model was never asked, or nobody can know what it answered: the gateway had just started
#: and did not have the key of the model yet, or it stopped while the request was open.
SAYS_NOTHING_ABOUT_THE_MODEL = frozenset({"router.model_key_missing", "router.gateway_stopped"})


@dataclass(frozen=True, slots=True, kw_only=True)
class StepTaken:
    """One step that a move took, and what the gateway reported from it."""

    number: int
    position: int
    percent: int
    started_at: datetime
    reason: str
    author: str
    requests: int
    errors: int
    old_requests: int
    without_conversation: int

    @property
    def measured_percent(self) -> float | None:
        both = self.requests + self.old_requests
        return 100 * self.requests / both if both else None


@dataclass(frozen=True, slots=True, kw_only=True)
class Move:
    """A rollout with everything that the contract does not show."""

    id: str
    task: str
    from_model: str
    from_target_id: str
    from_name: str
    to_model: str
    to_target_id: str
    to_name: str
    plan: tuple[RolloutStep, ...]
    percent: int
    state: RolloutState
    state_reason: str
    started_at: datetime
    ended_at: datetime | None
    ready_at: datetime | None
    switch_id: str | None
    stops_model: bool
    steps: tuple[StepTaken, ...]
    """The last one is the present one."""
    limits: tuple[WatchedLimit, ...] = ()
    goes_on_alone: bool = False
    """The app takes the next step by itself when every limit was measured and kept."""
    alert: str | None = None
    """What the app did by itself, until a person has seen it."""
    alert_at: datetime | None = None

    @property
    def now(self) -> StepTaken:
        return self.steps[-1]

    @property
    def is_active(self) -> bool:
        return self.ended_at is None

    @property
    def is_last_step(self) -> bool:
        return self.now.position == len(self.plan) - 1

    @property
    def later_steps(self) -> tuple[RolloutStep, ...]:
        return self.plan[self.now.position + 1 :] if self.is_active else ()

    @property
    def step_before(self) -> int | None:
        """The place in the plan of the last smaller share that it had. None: it began here."""
        return max((s.position for s in self.steps if s.position < self.now.position), default=None)

    @property
    def sample_percent(self) -> int:
        """The share of the new answers that gets a score."""
        found = (one.limit for one in self.limits if one.limit.kind is LimitKind.QUALITY)
        return next((limit.sample_percent for limit in found), 0)

    @property
    def missing_requests(self) -> int:
        wanted = self.plan[self.now.position].min_requests if self.is_active else 0
        return max(0, wanted - self.now.requests)

    @property
    def earliest_next(self) -> datetime | None:
        """When the minimum time of this step is over. None while the new model starts."""
        if self.ready_at is None:
            return None
        minutes = self.plan[self.now.position].min_minutes
        return max(self.ready_at, self.now.started_at) + timedelta(minutes=minutes)

    def as_rollout(self) -> Rollout:
        return Rollout(
            id=self.id,
            task=self.task,
            from_target_id=self.from_target_id,
            to_target_id=self.to_target_id,
            steps=self.plan,
            step_index=self.now.position,
            percent=self.percent,
            state=self.state,
            state_reason=self.state_reason,
            requests=self.now.requests,
            errors=self.now.errors,
            missing_requests=self.missing_requests,
            started_at=self.started_at,
            step_started_at=self.now.started_at,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class NewMove:
    task: str
    from_model: str
    from_target_id: str
    from_name: str
    to_model: str
    to_target_id: str
    to_name: str
    plan: tuple[RolloutStep, ...]
    reason: str
    is_ready: bool
    stops_model: bool
    limits: tuple[RolloutLimit, ...] = ()
    goes_on_alone: bool = False
    id: str = field(default_factory=new_id)


@dataclass(frozen=True, slots=True, kw_only=True)
class ByTheApp:
    """Something that the app did by itself."""

    details: Details
    """For the activity log: the value, its limit and the time."""
    is_alert: bool = True
    """A person should see it."""


class RolloutStore:
    def __init__(self, parts: Parts) -> None:
        self._parts = parts

    # Reading

    def active(self) -> list[Move]:
        """The oldest first."""
        return self._select(only_active=True)

    def every(self) -> list[Move]:
        """The newest first."""
        return self._select(only_active=False)[::-1]

    def get(self, rollout_id: str) -> Move:
        with self._parts.read_session() as session:
            return _move(session, _row(session, rollout_id))

    def _select(self, *, only_active: bool) -> list[Move]:
        query = select(RolloutRow).order_by(RolloutRow.started_at, RolloutRow.id)
        if only_active:
            query = query.where(RolloutRow.ended_at.is_(None))
        with self._parts.read_session() as session:
            return [_move(session, row) for row in session.scalars(query).all()]

    # What a person or the app does

    def add(self, new: NewMove, reason_now: str) -> Move:
        now = self._parts.clock()
        with self._parts.session() as session:
            there = select(RolloutRow.id).where(
                RolloutRow.task == new.task, RolloutRow.ended_at.is_(None)
            )
            if session.scalar(there) is not None:
                raise RolloutConflictError(f"The task “{new.task}” already moves in steps.")
            row = RolloutRow(
                id=new.id,
                task=new.task,
                from_model=new.from_model,
                from_target_id=new.from_target_id,
                from_name=new.from_name,
                to_model=new.to_model,
                to_target_id=new.to_target_id,
                to_name=new.to_name,
                plan=json.dumps([asdict(step) for step in new.plan]),
                percent=new.plan[0].percent,
                state=RolloutState.RUNNING,
                state_reason=reason_now,
                started_at=now,
                ready_at=now if new.is_ready else None,
                stops_model=new.stops_model,
                goes_on_alone=new.goes_on_alone,
            )
            session.add(row)
            self._add_step(session, row, 0, new.reason, self._parts.security.identity.current())
            add_limits(session, row.id, new.limits)
            self._record(
                session,
                "router.move_started",
                row,
                new.reason,
                self._parts.security.identity.current(),
            )
            return self._changed(session, row)

    def go_to(
        self, rollout_id: str, position: int, reason: str, *, act: ByTheApp | None = None
    ) -> Move:
        """Begin the step at this place of the plan. The way back waits there for a person."""
        actor = THE_APP if act is not None else self._parts.security.identity.current()
        with self._parts.session() as session:
            row = _row(session, rollout_id)
            is_back = position < _steps(session, row.id)[-1].position
            before = row.percent
            row.percent = json.loads(row.plan)[position]["percent"]
            row.state = RolloutState.HELD if is_back else RolloutState.RUNNING
            row.state_reason = reason
            self._add_step(session, row, position, reason, actor)
            begin_step(session, row.id)
            self._record(session, "router.move_step", row, reason, actor, before, act)
            return self._changed(session, row)

    def go_on(self, rollout_id: str, reason: str) -> Move:
        """End a hold without another share."""
        with self._parts.session() as session:
            row = _row(session, rollout_id)
            row.state, row.state_reason = RolloutState.RUNNING, reason
            self._record(
                session,
                "router.move_step",
                row,
                reason,
                self._parts.security.identity.current(),
                row.percent,
            )
            return self._changed(session, row)

    def hold(
        self, rollout_id: str, reason: str, actor: Actor, *, act: ByTheApp | None = None
    ) -> Move:
        with self._parts.session() as session:
            row = _row(session, rollout_id)
            self._hold(session, row, reason, actor, act)
            return self._changed(session, row)

    def end(
        self,
        rollout_id: str,
        state: RolloutState,
        reason: str,
        actor: Actor,
        *,
        act: ByTheApp | None = None,
    ) -> Move:
        with self._parts.session() as session:
            row = _row(session, rollout_id)
            before, action = row.percent, "router.move_finished"
            if state is RolloutState.TAKEN_BACK:
                row.percent, action = 0, "router.move_taken_back"
            else:
                # The new version stays, so its server does too.
                row.stops_model = False
            row.state, row.state_reason = state, reason
            row.ended_at = self._parts.clock()
            end_watch(session, row.id)
            self._record(session, action, row, reason, actor, before, act)
            return self._changed(session, row)

    def alert_seen(self, rollout_id: str) -> Move:
        with self._parts.session() as session:
            row = _row(session, rollout_id)
            if row.alert is not None:
                row.alert = row.alert_at = None
                actor = self._parts.security.identity.current()
                self._record(session, "router.move_alert_seen", row, row.state_reason, actor)
            return self._changed(session, row)

    # What the app notes on the way. It changes no share.

    def note(self, rollout_id: str, state_reason: str, *, is_ready: bool = False) -> Move:
        with self._parts.session() as session:
            row = _row(session, rollout_id)
            row.state_reason = state_reason
            if is_ready:
                row.ready_at = self._parts.clock()
            return self._changed(session, row)

    def set_switch(self, rollout_id: str, switch_id: str | None) -> None:
        with self._parts.session() as session:
            _row(session, rollout_id).switch_id = switch_id

    def with_model_to_stop(self) -> list[Move]:
        """Moves that went back, whose model server may still run."""
        query = select(RolloutRow).where(
            RolloutRow.state == RolloutState.TAKEN_BACK, RolloutRow.stops_model.is_(True)
        )
        with self._parts.read_session() as session:
            return [_move(session, row) for row in session.scalars(query).all()]

    def model_stopped(self, rollout_id: str) -> None:
        with self._parts.session() as session:
            _row(session, rollout_id).stops_model = False

    # What the gateway reports

    def count(self, session: Session, entries: Sequence[Mapping[str, Any]]) -> None:
        """Count new entries of the log for the step that chose their model, in the same
        transaction that stores them. So each one counts exactly once."""
        for entry in entries:
            if entry.get("rollout_id") is None or entry["is_test"]:
                continue
            row = session.get(RolloutRow, entry["rollout_id"])
            step = session.get(RolloutStepRow, (entry["rollout_id"], entry["rollout_step"]))
            if row is None or step is None:
                continue
            step.without_conversation += not _names_its_conversation(entry)
            if not entry["rollout_new"]:
                step.old_requests += 1
                continue
            step.requests += 1
            answered = _answered(entry, row.to_target_id)
            is_now = row.ended_at is None and step.number == _steps(session, row.id)[-1].number
            if is_now:
                note_request(session, row.id, step.number, entry, answered)
            if answered is None:
                continue
            step.errors += not answered
            step.errors_in_a_row = 0 if answered else step.errors_in_a_row + 1
            if (
                step.errors_in_a_row >= ERRORS_BEFORE_HOLD
                and row.state == RolloutState.RUNNING
                and is_now
            ):
                reason = (
                    f"“{row.to_name}” gave no answer to {ERRORS_BEFORE_HOLD} requests in a row, "
                    "so this step is on hold. The gateway asks the other models instead."
                )
                self._hold(session, row, reason, THE_APP, ByTheApp(details={}))
                self._parts.publish(TOPIC_ROLLOUT_CHANGED, {"rollout_id": row.id})

    # Helpers

    def _add_step(
        self, session: Session, row: RolloutRow, position: int, reason: str, author: Actor
    ) -> None:
        session.flush()
        session.add(
            RolloutStepRow(
                rollout_id=row.id,
                number=len(_steps(session, row.id)) + 1,
                position=position,
                percent=row.percent,
                started_at=self._parts.clock(),
                reason=reason,
                author=author.name,
                requests=0,
                errors=0,
                errors_in_a_row=0,
                old_requests=0,
                without_conversation=0,
            )
        )

    def _hold(
        self,
        session: Session,
        row: RolloutRow,
        reason: str,
        actor: Actor,
        act: ByTheApp | None = None,
    ) -> None:
        row.state, row.state_reason = RolloutState.HELD, reason
        self._record(session, "router.move_held", row, reason, actor, act=act)

    def _record(
        self,
        session: Session,
        action: str,
        row: RolloutRow,
        reason: str,
        actor: Actor,
        percent_before: int | None = None,
        act: ByTheApp | None = None,
    ) -> None:
        details: Details = {
            "task": row.task,
            "from_target_id": row.from_target_id,
            "to_target_id": row.to_target_id,
            "percent": row.percent,
            "reason": reason[:300],
        }
        if percent_before is not None:
            details = {**details, "percent_before": percent_before}
        if act is not None:
            details = {**details, **act.details}
            if act.is_alert:
                row.alert, row.alert_at = reason, self._parts.clock()
                # For whoever tells a person about it. The data of an event holds no texts.
                alert = {"rollout_id": row.id, "alert": str(row.state)}
                self._parts.publish(TOPIC_ROLLOUT_CHANGED, alert)
        self._parts.security.audit.record(
            action,
            "rollout",
            row.id,
            details,
            category=AuditCategory.DEPLOYMENT,
            actor=actor,
            session=session,
        )

    def _changed(self, session: Session, row: RolloutRow) -> Move:
        session.flush()
        self._parts.publish(TOPIC_ROLLOUT_CHANGED, {"rollout_id": row.id})
        return _move(session, row)


def _names_its_conversation(entry: Mapping[str, Any]) -> bool:
    """The gateway also knows a conversation by its texts, and then says so."""
    known = (entry.get("details") or {}).get("conversation") or {}
    return entry["conversation_digest"] is not None and known.get("by") != "text"


def _answered(entry: Mapping[str, Any], new: str) -> bool | None:
    """Whether the new model answered a request of its share. None: nobody can tell, because
    the caller left, the request itself was wrong, it went to a stronger model at once, or the
    gateway could not ask the model or hear its answer."""
    codes = {one["target_id"]: one["error_code"] for one in entry.get("failed_models") or ()}
    codes.setdefault(entry["target_id"], entry.get("error_code"))
    if codes.get(new) in SAYS_NOTHING_ABOUT_THE_MODEL:
        return None
    if (first := first_answer(entry.get("details"))) is not None and first["target_id"] == new:
        return True
    if entry["target_id"] != new:
        hard = (entry.get("details") or {}).get("hard_case") or {}
        return None if hard.get("outcome") in ("passed_up", "stays") else False
    if entry["result"] in (Result.CANCELLED, Result.REFUSED):
        return None
    return entry["result"] not in (Result.FAILED, Result.INTERRUPTED)


def _row(session: Session, rollout_id: str) -> RolloutRow:
    row = session.get(RolloutRow, rollout_id)
    if row is None:
        raise RouterNotFoundError(f"There is no move with the ID {rollout_id}.")
    return row


def _steps(session: Session, rollout_id: str) -> Sequence[RolloutStepRow]:
    return session.scalars(
        select(RolloutStepRow)
        .where(RolloutStepRow.rollout_id == rollout_id)
        .order_by(RolloutStepRow.number)
    ).all()


def _move(session: Session, row: RolloutRow) -> Move:
    return Move(
        id=row.id,
        task=row.task,
        from_model=row.from_model,
        from_target_id=row.from_target_id,
        from_name=row.from_name,
        to_model=row.to_model,
        to_target_id=row.to_target_id,
        to_name=row.to_name,
        plan=tuple(RolloutStep(**step) for step in json.loads(row.plan)),
        percent=row.percent,
        state=RolloutState(row.state),
        state_reason=row.state_reason,
        started_at=row.started_at,
        ended_at=row.ended_at,
        ready_at=row.ready_at,
        switch_id=row.switch_id,
        stops_model=row.stops_model,
        steps=tuple(
            StepTaken(
                number=step.number,
                position=step.position,
                percent=step.percent,
                started_at=step.started_at,
                reason=step.reason,
                author=step.author,
                requests=step.requests,
                errors=step.errors,
                old_requests=step.old_requests,
                without_conversation=step.without_conversation,
            )
            for step in _steps(session, row.id)
        ),
        limits=limits_of(session, row.id),
        goes_on_alone=row.goes_on_alone,
        alert=row.alert,
        alert_at=row.alert_at,
    )
