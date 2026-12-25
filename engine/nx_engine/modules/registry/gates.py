"""Holds back the important steps until a person has decided (REG-4, REG-7).

A gate is one question. It is stored before anybody sees it, so it survives a closed app. The
answer is stored with an exact copy of what the person saw.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Sequence
from dataclasses import replace

from pydantic import TypeAdapter
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nx_engine.contracts.registry import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    TOPIC_GATE_DECIDED,
    TOPIC_GATE_OPENED,
    Gate,
    GateChangedError,
    GateCheck,
    GateClosedError,
    GateDecision,
    GateKind,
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
    why_not,
)
from nx_engine.contracts.security import (
    LOCAL_USER,
    THE_APP,
    Actor,
    ActorKind,
    Audit,
    AuditCategory,
    Details,
)
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.registry.crypto import canonical
from nx_engine.modules.registry.models import (
    DecisionRow,
    DecisionSubjectRow,
    GateRow,
    GateSettingRow,
)
from nx_engine.modules.registry.ports import (
    Clock,
    DeciderRule,
    OpenSession,
    Publish,
    anyone_may_decide,
    one_line,
)

_log = logging.getLogger(__name__)
_request = TypeAdapter(GateRequest)
_CLOSED = "This was decided or withdrawn already."
_ATTEMPTS = 3


type StoreRecord = Callable[[Session, GateDecision], None]
type Witness = Callable[[GateRequest], StoreRecord]
"""Makes the record of an approval. It is called before the decision, while no session is open.
What it returns stores the record, in the transaction that also stores the decision. When one of
the two raises, nothing was decided."""


class GateService:
    """Implements ``Gates``."""

    def __init__(
        self,
        *,
        session: OpenSession,
        read_session: OpenSession,
        audit: Audit,
        publish: Publish,
        decider_rule: DeciderRule = anyone_may_decide,
        clock: Clock = utc_now,
    ) -> None:
        self._session = session
        self._read = read_session
        self._audit = audit
        self._publish = publish
        self._decider_rule = decider_rule
        self._clock = clock
        self._owners: dict[GateKind, GateOwner] = {}
        self._witnesses: dict[GateKind, Witness] = {}

    def provide_owner(self, kind: GateKind, owner: GateOwner) -> None:
        self._owners[kind] = owner

    def provide_witness(self, kind: GateKind, witness: Witness) -> None:
        """From now on an approval of this kind is stored only together with its record."""
        self._witnesses[kind] = witness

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
            return self._answer(
                gate.id,
                request.digest,
                True,
                check.reason,
                None,
                THE_APP,
                store_record=self._witness(request),
                is_automatic=True,
            )
        raise GateOpenError(gate)

    def check_gate(self, request: GateRequest) -> GateCheck:
        with self._read() as session:
            return self.check_in(session, request)

    def check_in(self, session: Session, request: GateRequest) -> GateCheck:
        """The same, for a caller that has a session open."""
        newest = newest_decision(session, subject_key(request))
        reason = why_not(request, newest, self._clock())
        if reason is None and newest is not None:
            return GateCheck(is_allowed=True, reason=newest.reason, decision=newest)
        setting = _setting(session, request.project_id, request.kind)
        if not setting.is_on and not request.problems:
            why = f"This gate is off for the project. {setting.reason or ''}".strip()
            return GateCheck(is_allowed=True, reason=why)
        return GateCheck(is_allowed=False, reason=reason or "", decision=newest)

    def open_gate(self, request: GateRequest, *, actor: Actor | None = None) -> Gate:
        if not request.subjects:
            raise ValueError("a gate needs at least one subject")
        who = actor or LOCAL_USER
        for attempt in range(_ATTEMPTS):
            try:
                with self._session() as session:
                    row = _open_row(session, subject_key(request))
                    if row is not None:
                        self._update(row, request)
                        return _gate(session, row)
                    row = self._add(session, request, who)
                    gate = _gate(session, row)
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
            gate = _gate(session, _load(session, gate_id))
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
            return _gate(session, row)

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
            items = tuple(_gate(session, row) for row in rows[:limit])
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
    ) -> GateDecision:
        gate = self.get_gate(gate_id)  # with the evidence of this moment
        if gate.state is not GateState.OPEN:
            raise GateClosedError(_CLOSED)
        who = actor or LOCAL_USER
        store_record = None
        if approve and seen == gate.request.digest:
            check_answer(
                gate.request, approve=True, reason=reason, override=override, now=self._clock()
            )
            # It asks other modules and the secret store, so no session is open here.
            store_record = self._witness(gate.request)
        decision = self._answer(
            gate_id, seen, approve, reason, override, who, store_record=store_record
        )
        owner = self._owners.get(decision.request.kind)
        if owner is not None:
            try:
                owner.decided(decision)
            except Exception:
                # The decision stands. The person can start the step again.
                _log.exception("The step after decision %s did not start.", decision.id)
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
        store_record: StoreRecord | None = None,
        is_automatic: bool = False,
    ) -> GateDecision:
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
            opened_by = _actor(row.opened_by_kind, row.opened_by_name)
            if not is_automatic and (why := self._decider_rule(request, opened_by, actor)):
                raise GateRefusedError(why, next_step="Ask another person to decide.")
            if override is not None:
                override = replace(override, approver_name=override.approver_name.strip())
            decision = GateDecision(
                id=new_id(),
                gate_id=row.id,
                request=request,
                is_approved=approve,
                reason=reason.strip(),
                requested_by=opened_by,
                decided_by=actor,
                decided_at=now,
                override=override,
                is_automatic=is_automatic,
            )
            _store(session, row.subject_key, row.digest, decision)
            if store_record is not None:
                store_record(session, decision)
            row.state = GateState.APPROVED if approve else GateState.REFUSED
            subject = request.subjects[0]
            details: Details = {
                "decision_id": decision.id,
                "approved": approve,
                "reason": one_line(decision.reason),
                "subject_type": subject.type,
                "subject_id": subject.id,
                "subject_version": one_line(subject.version),
                "evidence_digest": row.digest,
                "same_person": decision.same_person,
                "gate_was_off": is_automatic,
                "problem_count": len(request.problems),
                "override_by": None if override is None else one_line(override.approver_name),
                "override_ends_at": None if override is None else override.ends_at.isoformat(),
            }
            self._record(session, "registry.gate_decided", row, details, actor)
            gate = _gate(session, row)
        self._publish(TOPIC_GATE_DECIDED, gate.as_dict())
        return decision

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
            row.state = GateState.WITHDRAWN
            details: Details = {"reason": one_line(reason)}
            self._record(session, "registry.gate_withdrawn", row, details, actor)
            return _gate(session, row)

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
        row.ended_by = (actor or LOCAL_USER).name
        row.end_reason = reason.strip()
        gate = _load(session, row.gate_id)
        details: Details = {"decision_id": row.id, "reason": one_line(reason)}
        self._record(session, "registry.decision_ended", gate, details, actor)

    # Settings

    def gate_settings(self, project_id: str) -> tuple[GateSetting, ...]:
        with self._read() as session:
            return tuple(_setting(session, project_id, kind) for kind in GateKind)

    def set_gate(
        self,
        project_id: str,
        kind: GateKind,
        *,
        is_on: bool,
        reason: str,
        actor: Actor | None = None,
    ) -> GateSetting:
        if not reason.strip():
            raise GateRefusedError(
                "Turning a gate on or off needs a reason.",
                next_step="Write one sentence that says why.",
            )
        who = actor or LOCAL_USER
        with self._session() as session:
            before = _setting(session, project_id, kind).is_on
            session.merge(
                GateSettingRow(
                    project_id=project_id,
                    kind=kind,
                    is_on=is_on,
                    reason=reason.strip(),
                    changed_by_kind=who.kind,
                    changed_by_name=who.name,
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
                    "is_on_before": before,
                    "is_on": is_on,
                    "reason": one_line(reason),
                },
                category=AuditCategory.POLICY_CHANGE,
                project_id=project_id,
                actor=who,
                session=session,
            )
            return _setting(session, project_id, kind)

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
        requested_by=_actor(row.requested_by_kind, row.requested_by_name),
        decided_by=_actor(row.decided_by_kind, row.decided_by_name),
        decided_at=row.decided_at,
        override=override,
        is_automatic=row.is_automatic,
        ended_at=row.ended_at,
        end_reason=row.end_reason,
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
            decided_by_kind=decision.decided_by.kind,
            decided_by_name=decision.decided_by.name,
            decided_at=decision.decided_at,
            approver_name=None if override is None else override.approver_name,
            override_ends_at=None if override is None else override.ends_at,
            is_automatic=decision.is_automatic,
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


def _gate(session: Session, row: GateRow) -> Gate:
    decision = None
    if row.state in (GateState.APPROVED, GateState.REFUSED):
        found = session.scalar(select(DecisionRow).where(DecisionRow.gate_id == row.id))
        decision = None if found is None else decision_of(found)
    return Gate(
        id=row.id,
        state=GateState(row.state),
        request=_request.validate_python(row.request),
        opened_by=_actor(row.opened_by_kind, row.opened_by_name),
        opened_at=row.opened_at,
        changed_at=row.changed_at,
        decision=decision,
    )


def _setting(session: Session, project_id: str, kind: GateKind) -> GateSetting:
    row = session.get(GateSettingRow, (project_id, kind.value))
    if row is None:
        return GateSetting(kind=kind, is_on=True)
    return GateSetting(
        kind=kind,
        is_on=row.is_on,
        reason=row.reason,
        changed_by=_actor(row.changed_by_kind, row.changed_by_name),
        changed_at=row.changed_at,
    )


def _actor(kind: str, name: str) -> Actor:
    return Actor(kind=ActorKind(kind), name=name)
