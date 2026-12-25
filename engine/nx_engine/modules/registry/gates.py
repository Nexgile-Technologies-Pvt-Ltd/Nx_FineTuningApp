"""Holds back the important steps until a person has decided (REG-4, REG-7).

A gate is one question. It is stored before anybody sees it, so it survives a closed app. The
answer is stored with an exact copy of what the person saw.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from pydantic import TypeAdapter
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nx_engine.contracts.registry import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    TOPIC_GATE_CHANGED,
    TOPIC_GATE_DECIDED,
    TOPIC_GATE_OPENED,
    Gate,
    GateApproval,
    GateChangedError,
    GateCheck,
    GateClosedError,
    GateDecision,
    GateKind,
    GateMaker,
    GateNotFoundError,
    GateOpenError,
    GateOverride,
    GateOwner,
    GatePage,
    GateRefusedError,
    GateRequest,
    GateSetting,
    GateState,
    InvalidCursorError,
    check_answer,
    check_approvals_needed,
    join_approvals,
    why_not,
)
from nx_engine.contracts.security import (
    THE_APP,
    Actor,
    ActorKind,
    Audit,
    AuditCategory,
    Details,
)
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.registry.approvers import ANOTHER, Approvers
from nx_engine.modules.registry.crypto import canonical
from nx_engine.modules.registry.makers import Makers
from nx_engine.modules.registry.models import (
    ApprovalRow,
    DecisionRow,
    DecisionSubjectRow,
    GateRow,
    GateSettingRow,
)
from nx_engine.modules.registry.ports import Clock, OpenSession, Publish, one_line

_log = logging.getLogger(__name__)
_request = TypeAdapter(GateRequest)
_makers = TypeAdapter(tuple[GateMaker, ...])
_given = TypeAdapter(tuple[GateApproval, ...])
_CLOSED = "This was decided or withdrawn already."
_ATTEMPTS = 3
#: On the team server these always need a person. Whoever could turn them off could otherwise
#: release their own work.
_ALWAYS_ON_FOR_A_TEAM = frozenset({GateKind.PROMOTION, GateKind.ROUTING})


type StoreRecord = Callable[[Session, GateDecision], None]
type Witness = Callable[[GateRequest], StoreRecord]
"""Makes the record of an approval. It is called before the decision, while no session is open.
What it returns stores the record, in the transaction that also stores the decision. When one of
the two raises, nothing was decided."""
type FindMakers = Callable[[GateRequest], tuple[GateMaker, ...]]


class _ApprovedMeanwhileError(Exception):
    """Another approval came in between, so this one is the last, and needs its record."""


class GateService:
    """Implements ``Gates``."""

    def __init__(
        self,
        *,
        session: OpenSession,
        read_session: OpenSession,
        audit: Audit,
        publish: Publish,
        approvers: Approvers,
        makers: Makers,
        clock: Clock = utc_now,
    ) -> None:
        self._session = session
        self._read = read_session
        self._audit = audit
        self._publish = publish
        self._approvers = approvers
        self._makers = makers
        self._clock = clock
        self._owners: dict[GateKind, GateOwner] = {}
        self._find_makers: dict[GateKind, FindMakers] = {}
        self._witnesses: dict[GateKind, Witness] = {}

    @property
    def is_team(self) -> bool:
        """On the team server another person has to approve. In the desktop app there is one."""
        return self._approvers.is_team()

    def can_be_off(self, kind: GateKind) -> bool:
        return not self.is_team or kind not in _ALWAYS_ON_FOR_A_TEAM

    def provide_owner(self, kind: GateKind, owner: GateOwner) -> None:
        self._owners[kind] = owner

    def provide_witness(self, kind: GateKind, witness: Witness) -> None:
        """From now on an approval of this kind is stored only together with its record."""
        self._witnesses[kind] = witness

    def provide_makers(self, kind: GateKind, find: FindMakers) -> None:
        """For a gate about something that was made of more than its subjects."""
        self._find_makers[kind] = find

    def who_made(self, request: GateRequest) -> tuple[GateMaker, ...]:
        """It asks other modules, so do not call it while a session is open."""
        return self._find_makers.get(request.kind, self._makers.of)(request)

    def why_not_approve(self, gate: Gate, made_by: Sequence[GateMaker]) -> str | None:
        """Why whoever is acting now cannot approve this. None when they can."""
        if any(_same_person(it.by, self._approvers.current()) for it in _counting(gate)):
            return "You approved this already. Another person has to approve it too."
        return self._approvers.why_not(
            project_id=gate.request.project_id, made_by=made_by, asked_by=gate.opened_by
        )

    def _witness(self, request: GateRequest) -> StoreRecord | None:
        found = self._witnesses.get(request.kind)
        return None if found is None else found(request)

    # Ask

    def require(self, request: GateRequest, *, actor: Actor | None = None) -> GateDecision:
        check = self.check_gate(request)
        if check.is_allowed and check.decision is not None:
            return check.decision
        gate = self.open_gate(request, actor=actor)
        if check.is_allowed:
            return self._decided_now(
                gate.id,
                request.digest,
                True,
                check.reason,
                None,
                THE_APP,
                made_by=self.who_made(request),
                store_record=self._witness(request),
                is_automatic=True,
            )
        raise GateOpenError(gate)

    def decide_by_rule(
        self, request: GateRequest, *, allowed_by: Actor, reason: str
    ) -> GateDecision:
        """``allowed_by`` has said yes beforehand. They need the same right as for an answer, and
        may not have built what this is about."""
        with self._read() as session:
            needed = self._setting(session, request.project_id, request.kind).approvals_needed
        if needed > 1:
            raise GateRefusedError(
                "This project wants two people to look at each release, so no rule can do it.",
                next_step="Ask for the release, and let two people decide.",
            )
        made_by = self.who_made(request)
        self._approvers.check(
            allowed_by, project_id=request.project_id, approve=True, made_by=made_by
        )
        gate = self.open_gate(request, actor=THE_APP)
        return self._decided_now(
            gate.id,
            request.digest,
            True,
            reason,
            None,
            allowed_by,
            made_by=made_by,
            store_record=self._witness(request),
            is_automatic=True,
        )

    def check_gate(self, request: GateRequest) -> GateCheck:
        with self._read() as session:
            return self.check_in(session, request)

    def check_in(self, session: Session, request: GateRequest) -> GateCheck:
        """The same, for a caller that has a session open."""
        newest = newest_decision(session, subject_key(request))
        reason = why_not(request, newest, self._clock())
        if reason is None and newest is not None:
            return GateCheck(is_allowed=True, reason=newest.reason, decision=newest)
        setting = self._setting(session, request.project_id, request.kind)
        if not setting.is_on and not request.problems:
            why = f"This gate is off for the project. {setting.reason or ''}".strip()
            return GateCheck(is_allowed=True, reason=why)
        return GateCheck(is_allowed=False, reason=reason or "", decision=newest)

    def open_gate(self, request: GateRequest, *, actor: Actor | None = None) -> Gate:
        if not request.subjects:
            raise ValueError("a gate needs at least one subject")
        who = actor or self._approvers.current()
        for attempt in range(_ATTEMPTS):
            try:
                with self._session() as session:
                    row = _open_row(session, subject_key(request))
                    if row is not None:
                        self._update(row, request)
                        return self._gate(session, row)
                    row = self._add(session, request, who)
                    gate = self._gate(session, row)
            except IntegrityError:
                # Somebody else asked the same question at the same moment.
                if attempt + 1 == _ATTEMPTS:
                    raise
                continue
            self._publish(TOPIC_GATE_OPENED, gate.as_dict())
            return gate
        raise AssertionError("unreachable")

    def _add(self, session: Session, request: GateRequest, actor: Actor) -> GateRow:
        now = self._clock()
        row = GateRow(
            id=new_id(),
            subject_key=subject_key(request),
            kind=request.kind,
            project_id=request.project_id,
            state=GateState.OPEN,
            request=_request.dump_python(request, mode="json"),
            digest=request.digest,
            opened_by_kind=actor.kind,
            opened_by_name=actor.name,
            opened_by_id=actor.id,
            opened_at=now,
            changed_at=now,
        )
        session.add(row)
        session.flush()
        self._record(
            session, "registry.gate_opened", row, {"title": one_line(request.title)}, actor
        )
        return row

    def _update(self, row: GateRow, request: GateRequest) -> None:
        if row.digest != request.digest:
            row.request = _request.dump_python(request, mode="json")
            row.digest = request.digest
            row.changed_at = self._clock()

    # Look

    def get_gate(self, gate_id: str) -> Gate:
        with self._read() as session:
            gate = self._gate(session, _load(session, gate_id))
        owner = self._owners.get(gate.request.kind)
        if gate.state is not GateState.OPEN or owner is None:
            return gate
        # The owner may ask other modules, so no session is open here.
        request = owner.refresh(gate.request)
        if request is None:
            reason = "The step is no longer possible."
            return self.withdraw_gate(gate_id, reason=reason, actor=THE_APP)
        if request.digest == gate.request.digest:
            return gate
        with self._session() as session:
            row = _load(session, gate_id, lock=True)
            if row.state == GateState.OPEN:
                self._update(row, request)
            return self._gate(session, row)

    def list_gates(
        self,
        *,
        project_id: str | None = None,
        kinds: Sequence[GateKind] = (),
        states: Sequence[GateState] = (),
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> GatePage:
        if not 1 <= limit <= MAX_LIMIT:
            raise ValueError(f"limit must be from 1 to {MAX_LIMIT}")
        query = select(GateRow).order_by(GateRow.opened_at.desc(), GateRow.id.desc())
        if project_id is not None:
            query = query.where(GateRow.project_id == project_id)
        if kinds:
            query = query.where(GateRow.kind.in_(kinds))
        if states:
            query = query.where(GateRow.state.in_(states))
        with self._read() as session:
            if cursor is not None:
                last = session.get(GateRow, cursor)
                if last is None:
                    raise InvalidCursorError("This place in the list does not exist.")
                query = query.where(
                    (GateRow.opened_at < last.opened_at)
                    | ((GateRow.opened_at == last.opened_at) & (GateRow.id < last.id))
                )
            rows = session.scalars(query.limit(limit + 1)).all()
            items = tuple(self._gate(session, row) for row in rows[:limit])
        return GatePage(items=items, next_cursor=items[-1].id if len(rows) > limit else None)

    def decisions_about(
        self, subject_id: str, *, kind: GateKind | None = None
    ) -> tuple[GateDecision, ...]:
        with self._read() as session:
            found = decisions_about(session, subject_id)
        return tuple(one for one in found if kind in (None, one.request.kind))

    # Decide

    def decide(
        self,
        gate_id: str,
        *,
        seen: str,
        approve: bool,
        reason: str,
        override: GateOverride | None = None,
        actor: Actor | None = None,
    ) -> GateDecision | None:
        who = actor or self._approvers.current()
        for attempt in range(_ATTEMPTS):
            try:
                decision = self._decide(gate_id, seen, approve, reason, override, who)
                break
            except _ApprovedMeanwhileError:
                if attempt + 1 == _ATTEMPTS:
                    raise
        if decision is None:
            return None
        owner = self._owners.get(decision.request.kind)
        if owner is not None:
            try:
                owner.decided(decision)
            except Exception:
                # The decision stands. The person can start the step again.
                _log.exception("The step after decision %s did not start.", decision.id)
        return decision

    def _decide(
        self,
        gate_id: str,
        seen: str,
        approve: bool,
        reason: str,
        override: GateOverride | None,
        actor: Actor,
    ) -> GateDecision | None:
        gate = self.get_gate(gate_id)  # with the evidence of this moment
        if gate.state is not GateState.OPEN:
            raise GateClosedError(_CLOSED)
        made_by = self.who_made(gate.request)
        stand_in = self._approvers.check(
            actor,
            project_id=gate.request.project_id,
            approve=approve,
            made_by=made_by,
            asked_by=gate.opened_by,
        )
        store_record = None
        is_last = len(_counting(gate)) + 1 >= gate.approvals_needed
        if approve and is_last and seen == gate.request.digest:
            check_answer(
                gate.request, approve=True, reason=reason, override=override, now=self._clock()
            )
            # It asks other modules and the secret store, so no session is open here.
            store_record = self._witness(gate.request)
        return self._answer(
            gate_id,
            seen,
            approve,
            reason,
            override,
            actor,
            made_by=made_by,
            named_by="" if stand_in is None else stand_in.named_by.name,
            store_record=store_record,
        )

    def _decided_now(self, *answer: Any, **more: Any) -> GateDecision:
        decision = self._answer(*answer, **more)
        assert decision is not None, "nobody has to approve it"
        return decision

    def _answer(
        self,
        gate_id: str,
        seen: str,
        approve: bool,
        reason: str,
        override: GateOverride | None,
        actor: Actor,
        *,
        made_by: tuple[GateMaker, ...],
        named_by: str = "",
        store_record: StoreRecord | None = None,
        is_automatic: bool = False,
    ) -> GateDecision | None:
        with self._session() as session:
            row = _load(session, gate_id, lock=True)
            if row.state != GateState.OPEN:
                raise GateClosedError(_CLOSED)
            if row.digest != seen:
                raise GateChangedError(
                    "Something on this page changed after you opened it, so nothing was decided."
                )
            now = self._clock()
            request = _request.validate_python(row.request)
            check_answer(request, approve=approve, reason=reason, override=override, now=now)
            given: list[ApprovalRow] = []
            if approve and not is_automatic:
                given = self._add_approval(session, row, reason, override, actor, named_by, now)
                override = join_approvals([one for it in given if (one := _override(it))])
            needed = self._setting(session, row.project_id, request.kind).approvals_needed
            is_waiting = approve and not is_automatic and len(given) < needed
            if not is_waiting:
                if store_record is None and approve and request.kind in self._witnesses:
                    raise _ApprovedMeanwhileError
                decision = GateDecision(
                    id=new_id(),
                    gate_id=row.id,
                    request=request,
                    is_approved=approve,
                    reason=reason.strip(),
                    requested_by=_actor(row.opened_by_kind, row.opened_by_name, row.opened_by_id),
                    decided_by=actor,
                    decided_at=now,
                    override=override,
                    is_automatic=is_automatic,
                    made_by=made_by,
                    approvals=tuple(_approval(it, row.digest) for it in given),
                )
                self._close(session, row, decision, store_record)
            gate = self._gate(session, row)
        self._publish(TOPIC_GATE_CHANGED if is_waiting else TOPIC_GATE_DECIDED, gate.as_dict())
        return None if is_waiting else decision

    def _add_approval(
        self,
        session: Session,
        row: GateRow,
        reason: str,
        override: GateOverride | None,
        actor: Actor,
        named_by: str,
        now: datetime,
    ) -> list[ApprovalRow]:
        """This one, after those that count already."""
        given = [it for it in _approvals(session, row.id) if it.digest == row.digest]
        if any(_same_person(_approval(it, row.digest).by, actor) for it in given):
            raise GateRefusedError(f"{actor.name} approved this already.", next_step=ANOTHER)
        approval = ApprovalRow(
            id=new_id(),
            gate_id=row.id,
            digest=row.digest,
            by_kind=actor.kind,
            by_name=actor.name,
            by_id=actor.id,
            at=now,
            reason=reason.strip(),
            approver_name=None if override is None else override.approver_name,
            override_ends_at=None if override is None else override.ends_at,
            named_by=named_by,
        )
        session.add(approval)
        session.flush()
        details: Details = {
            "reason": one_line(reason),
            "evidence_digest": row.digest,
            "number": len(given) + 1,
            "stand_in_named_by": one_line(named_by) or None,
        }
        self._record(session, "registry.gate_approved", row, details, actor)
        return [*given, approval]

    def _close(
        self,
        session: Session,
        row: GateRow,
        decision: GateDecision,
        store_record: StoreRecord | None,
    ) -> None:
        _store(session, row.subject_key, row.digest, decision)
        if store_record is not None:
            store_record(session, decision)
        row.state = GateState.APPROVED if decision.is_approved else GateState.REFUSED
        subject = decision.request.subjects[0]
        override = decision.override
        details: Details = {
            "decision_id": decision.id,
            "approved": decision.is_approved,
            "reason": one_line(decision.reason),
            "subject_type": subject.type,
            "subject_id": subject.id,
            "subject_version": one_line(subject.version),
            "evidence_digest": row.digest,
            "same_person": decision.same_person,
            "approvals": len(decision.approvals),
            "gate_was_off": decision.is_automatic and not decision.by_rule,
            "allowed_by": decision.decided_by.name if decision.by_rule else None,
            "problem_count": len(decision.request.problems),
            "override_by": None if override is None else one_line(override.approver_name),
            "override_ends_at": None if override is None else override.ends_at.isoformat(),
        }
        actor = THE_APP if decision.is_automatic else decision.decided_by
        self._record(session, "registry.gate_decided", row, details, actor)

    def withdraw_gate(self, gate_id: str, *, reason: str, actor: Actor | None = None) -> Gate:
        if not reason.strip():
            raise GateRefusedError(
                "Withdrawing a question needs a reason.",
                next_step="Write one sentence that says why.",
            )
        with self._session() as session:
            row = _load(session, gate_id, lock=True)
            if row.state != GateState.OPEN:
                raise GateClosedError(_CLOSED)
            self.withdraw_in(session, row, reason, actor)
            return self._gate(session, row)

    def withdraw_in(
        self, session: Session, row: GateRow, reason: str, actor: Actor | None = None
    ) -> None:
        """In the same step as the change that ends the question."""
        row.state = GateState.WITHDRAWN
        details: Details = {"reason": one_line(reason)}
        self._record(session, "registry.gate_withdrawn", row, details, actor)

    def end_decision(
        self, decision_id: str, *, reason: str, actor: Actor | None = None
    ) -> GateDecision:
        if not reason.strip():
            raise GateRefusedError("Say why the decision ends.", next_step="Write a reason.")
        with self._session() as session:
            row = session.get(DecisionRow, decision_id, with_for_update=True)
            if row is None:
                raise GateNotFoundError(f"There is no decision with the ID {decision_id}.")
            self.end_in(session, row, reason, actor)
            return decision_of(row)

    def end_in(
        self, session: Session, row: DecisionRow, reason: str, actor: Actor | None = None
    ) -> None:
        """In the same step as the change that ends the decision."""
        if row.ended_at is not None:
            return
        row.ended_at = self._clock()
        row.ended_by = (actor or self._approvers.current()).name
        row.end_reason = reason.strip()
        gate = _load(session, row.gate_id)
        details: Details = {"decision_id": row.id, "reason": one_line(reason)}
        self._record(session, "registry.decision_ended", gate, details, actor)

    # Settings

    def gate_settings(self, project_id: str) -> tuple[GateSetting, ...]:
        with self._read() as session:
            return tuple(self._setting(session, project_id, kind) for kind in GateKind)

    def set_gate(
        self,
        project_id: str,
        kind: GateKind,
        *,
        is_on: bool,
        reason: str,
        approvals_needed: int | None = None,
        actor: Actor | None = None,
    ) -> GateSetting:
        if not reason.strip():
            raise GateRefusedError(
                "Turning a gate on or off needs a reason.",
                next_step="Write one sentence that says why.",
            )
        if not is_on and not self.can_be_off(kind):
            raise GateRefusedError(
                "This gate stays on, because otherwise somebody could release their own work.",
                next_step="Leave it on. Another person approves each step.",
            )
        who = actor or self._approvers.current()
        with self._session() as session:
            before = self._setting(session, project_id, kind)
            needed = before.approvals_needed if approvals_needed is None else approvals_needed
            check_approvals_needed(needed)
            if needed > 1 and not self.is_team:
                raise GateRefusedError(
                    "Only one person uses this app, so nobody could approve as the second one.",
                    next_step="Ask for one person. On a team server you can ask for two.",
                )
            session.merge(
                GateSettingRow(
                    project_id=project_id,
                    kind=kind,
                    is_on=is_on,
                    approvals_needed=needed,
                    reason=reason.strip(),
                    changed_by_kind=who.kind,
                    changed_by_name=who.name,
                    changed_by_id=who.id,
                    changed_at=self._clock(),
                )
            )
            session.flush()
            self._audit.record(
                "registry.gate_set",
                "gate_setting",
                f"{project_id}:{kind.value}",
                {
                    "kind": kind.value,
                    "is_on_before": before.is_on,
                    "is_on": is_on,
                    "approvals_needed_before": before.approvals_needed,
                    "approvals_needed": needed,
                    "reason": one_line(reason),
                },
                category=AuditCategory.POLICY_CHANGE,
                project_id=project_id,
                actor=who,
                session=session,
            )
            return self._setting(session, project_id, kind)

    def _setting(self, session: Session, project_id: str, kind: GateKind) -> GateSetting:
        row = session.get(GateSettingRow, (project_id, kind.value))
        if row is None:
            return GateSetting(kind=kind, is_on=True)
        return GateSetting(
            kind=kind,
            is_on=row.is_on or not self.can_be_off(kind),
            approvals_needed=row.approvals_needed if self.is_team else 1,
            reason=row.reason,
            changed_by=_actor(row.changed_by_kind, row.changed_by_name, row.changed_by_id),
            changed_at=row.changed_at,
        )

    def _gate(self, session: Session, row: GateRow) -> Gate:
        decision = None
        if row.state in (GateState.APPROVED, GateState.REFUSED):
            found = session.scalar(select(DecisionRow).where(DecisionRow.gate_id == row.id))
            decision = None if found is None else decision_of(found)
        kind = GateKind(row.kind)
        return Gate(
            id=row.id,
            state=GateState(row.state),
            request=_request.validate_python(row.request),
            opened_by=_actor(row.opened_by_kind, row.opened_by_name, row.opened_by_id),
            opened_at=row.opened_at,
            changed_at=row.changed_at,
            decision=decision,
            approvals=tuple(_approval(it, row.digest) for it in _approvals(session, row.id)),
            approvals_needed=self._setting(session, row.project_id, kind).approvals_needed,
        )

    def _record(
        self, session: Session, action: str, row: GateRow, details: Details, actor: Actor | None
    ) -> None:
        self._audit.record(
            action,
            "gate",
            row.id,
            {"kind": row.kind, **details},
            category=AuditCategory.APPROVAL,
            project_id=row.project_id,
            actor=actor,
            session=session,
        )


# Rows


def subject_key(request: GateRequest) -> str:
    """The same for the same question, whatever the evidence and the versions are."""
    subjects = sorted((subject.type, subject.id) for subject in request.subjects)
    asked = [request.kind.value, request.project_id, request.line_id, subjects]
    return hashlib.sha256(canonical(asked).encode()).hexdigest()


def newest_row(session: Session, key: str) -> DecisionRow | None:
    return session.scalar(
        select(DecisionRow)
        .where(DecisionRow.subject_key == key)
        .order_by(DecisionRow.decided_at.desc(), DecisionRow.id.desc())
        .limit(1)
    )


def newest_decision(session: Session, key: str) -> GateDecision | None:
    row = newest_row(session, key)
    return None if row is None else decision_of(row)


def decisions_about(session: Session, subject_id: str) -> list[GateDecision]:
    """Newest first."""
    rows = session.scalars(
        select(DecisionRow)
        .where(
            DecisionRow.id.in_(
                select(DecisionSubjectRow.decision_id).where(DecisionSubjectRow.id == subject_id)
            )
        )
        .order_by(DecisionRow.decided_at.desc(), DecisionRow.id.desc())
    )
    return [decision_of(row) for row in rows]


def decision_of(row: DecisionRow) -> GateDecision:
    override = None
    if row.approver_name is not None and row.override_ends_at is not None:
        override = GateOverride(approver_name=row.approver_name, ends_at=row.override_ends_at)
    return GateDecision(
        id=row.id,
        gate_id=row.gate_id,
        request=_request.validate_python(row.request),
        is_approved=row.is_approved,
        reason=row.reason,
        requested_by=_actor(row.requested_by_kind, row.requested_by_name, row.requested_by_id),
        decided_by=_actor(row.decided_by_kind, row.decided_by_name, row.decided_by_id),
        decided_at=row.decided_at,
        override=override,
        is_automatic=row.is_automatic,
        ended_at=row.ended_at,
        end_reason=row.end_reason,
        made_by=_makers.validate_python(row.made_by or ()),
        approvals=_given.validate_python(row.approvals or ()),
    )


def _store(session: Session, key: str, digest: str, decision: GateDecision) -> None:
    override = decision.override
    session.add(
        DecisionRow(
            id=decision.id,
            gate_id=decision.gate_id,
            subject_key=key,
            request=_request.dump_python(decision.request, mode="json"),
            digest=digest,
            is_approved=decision.is_approved,
            reason=decision.reason,
            requested_by_kind=decision.requested_by.kind,
            requested_by_name=decision.requested_by.name,
            requested_by_id=decision.requested_by.id,
            decided_by_kind=decision.decided_by.kind,
            decided_by_name=decision.decided_by.name,
            decided_by_id=decision.decided_by.id,
            decided_at=decision.decided_at,
            approver_name=None if override is None else override.approver_name,
            override_ends_at=None if override is None else override.ends_at,
            is_automatic=decision.is_automatic,
            made_by=_makers.dump_python(decision.made_by, mode="json"),
            approvals=_given.dump_python(decision.approvals, mode="json"),
        )
    )
    session.flush()
    for type, id in {(subject.type, subject.id) for subject in decision.request.subjects}:
        session.add(DecisionSubjectRow(decision_id=decision.id, type=type, id=id))


def _open_row(session: Session, key: str) -> GateRow | None:
    return session.scalar(
        select(GateRow)
        .where(GateRow.subject_key == key, GateRow.state == GateState.OPEN)
        .with_for_update()
    )


def _load(session: Session, gate_id: str, *, lock: bool = False) -> GateRow:
    row = session.get(GateRow, gate_id, with_for_update=lock)
    if row is None:
        raise GateNotFoundError(f"There is no decision page with the ID {gate_id}.")
    return row


def _approvals(session: Session, gate_id: str) -> Sequence[ApprovalRow]:
    return session.scalars(
        select(ApprovalRow)
        .where(ApprovalRow.gate_id == gate_id)
        .order_by(ApprovalRow.at, ApprovalRow.id)
    ).all()


def _approval(row: ApprovalRow, digest: str) -> GateApproval:
    return GateApproval(
        by=_actor(row.by_kind, row.by_name, row.by_id),
        at=row.at,
        reason=row.reason,
        named_by=row.named_by,
        is_outdated=row.digest != digest,
    )


def _override(row: ApprovalRow) -> GateOverride | None:
    if row.approver_name is None or row.override_ends_at is None:
        return None
    return GateOverride(approver_name=row.approver_name, ends_at=row.override_ends_at)


def _counting(gate: Gate) -> tuple[GateApproval, ...]:
    return tuple(it for it in gate.approvals if not it.is_outdated)


def _same_person(one: Actor, other: Actor) -> bool:
    """A name can change, and two people can have the same one."""
    return one.id == other.id if one.id or other.id else one == other


def _actor(kind: str, name: str, id: str) -> Actor:
    return Actor(kind=ActorKind(kind), name=name, id=id)
