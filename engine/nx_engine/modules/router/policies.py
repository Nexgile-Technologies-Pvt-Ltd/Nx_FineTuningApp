"""The versions of the policy, the draft, and which version is active."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nx_engine.contracts.router import RouterError, RouterNotFoundError
from nx_engine.contracts.security import THE_APP, Actor, Details
from nx_engine.core.ids import new_id
from nx_engine.modules.router.models import PolicyActivationRow, PolicyDraftRow, PolicyRow
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.policy import RoutingPolicy, digest_of

DRAFT = 1
MAX_REASON = 500
FIRST_REASON = "The first policy. Each request goes to the usual model of its agent."


class PolicyNotAllowedError(RouterError):
    """Something in the policy does not fit."""

    code = "router.policy_not_allowed"
    status = 422
    next_step = "Correct what the check names, then try again."


class PolicyChangedError(RouterError):
    """Somebody changed the draft or the active version in the meantime."""

    code = "router.policy_changed"
    status = 409
    next_step = "Look at both versions on the policy screen, then decide which one counts."


class PolicyDamagedError(RouterError):
    code = "router.policy_damaged"
    status = 409
    next_step = "Return to another version, or restore a backup of the workspace."


@dataclass(frozen=True, slots=True, kw_only=True)
class PolicyVersion:
    id: str
    number: int
    policy: RoutingPolicy | None
    """None when the digest does not fit: somebody changed it outside of the app."""
    author: str
    reason: str
    based_on: str | None
    created_at: datetime
    digest: str
    is_active: bool = False
    activated_at: datetime | None = None
    """The last time."""
    activated_by: str | None = None
    activation_reason: str | None = None

    def intact(self) -> RoutingPolicy:
        if self.policy is None:
            raise PolicyDamagedError(
                f"Version {self.number} of the policy was changed outside of the app, "
                "so it is not used."
            )
        return self.policy


@dataclass(frozen=True, slots=True, kw_only=True)
class PolicyDraft:
    policy: RoutingPolicy
    based_on: str
    revision: int
    author: str
    updated_at: datetime


class Policies:
    def __init__(self, parts: Parts) -> None:
        self._parts = parts

    # Versions

    def active(self) -> PolicyVersion:
        with self._parts.read_session() as session:
            version = _active(session)
        if version is None:
            with self._parts.session() as session:
                version = _active(session) or self._first(session)
        return version

    def versions(self) -> list[PolicyVersion]:
        """The newest first."""
        active = self.active()
        with self._parts.read_session() as session:
            rows = session.scalars(select(PolicyRow).order_by(PolicyRow.number.desc())).all()
            last = _last_activations(session)
        return [_version(row, last.get(row.id), active.id) for row in rows]

    def get(self, version_id: str) -> PolicyVersion:
        active = self.active()
        with self._parts.read_session() as session:
            row = _row(session, version_id)
            return _version(row, _last_activations(session).get(row.id), active.id)

    def _first(self, session: Session) -> PolicyVersion:
        """So that each decision can name a version."""
        row = self._add(session, RoutingPolicy(), FIRST_REASON, None, THE_APP)
        return self._activate(session, row, FIRST_REASON, None, THE_APP, "router.policy_activated")

    def _add(
        self,
        session: Session,
        policy: RoutingPolicy,
        reason: str,
        based_on: str | None,
        author: Actor,
    ) -> PolicyRow:
        number = (session.scalar(select(func.max(PolicyRow.number))) or 0) + 1
        text = policy.text()
        row = PolicyRow(
            id=new_id(),
            number=number,
            document=text,
            digest=digest_of(text, number, author.name, reason),
            author=author.name,
            reason=reason,
            based_on=based_on,
            created_at=self._parts.clock(),
        )
        session.add(row)
        return row

    def _activate(
        self,
        session: Session,
        row: PolicyRow,
        reason: str,
        before: PolicyVersion | None,
        author: Actor,
        action: str,
    ) -> PolicyVersion:
        activation = PolicyActivationRow(
            policy_id=row.id, at=self._parts.clock(), author=author.name, reason=reason
        )
        session.add(activation)
        details: Details = {
            "number": row.number,
            "number_before": before.number if before else None,
            "digest": row.digest,
            "reason": reason[:300],
        }
        self._record(session, action, row.id, details, author)
        return _version(row, activation, row.id)

    # The draft

    def draft(self) -> PolicyDraft | None:
        with self._parts.read_session() as session:
            row = session.get(PolicyDraftRow, DRAFT)
            return _draft(row) if row is not None else None

    def save_draft(
        self, policy: RoutingPolicy, *, revision: int | None, based_on: str | None = None
    ) -> PolicyDraft:
        """``revision`` is the one that the person has seen, and None for a new draft.
        Without ``based_on``, it stays as it was."""
        active = self.active()
        with self._parts.session() as session:
            row = session.get(PolicyDraftRow, DRAFT)
            if (row.revision if row is not None else None) != revision:
                raise PolicyChangedError(
                    "The draft was changed or discarded somewhere else in the meantime."
                )
            if based_on is not None:
                _row(session, based_on)
            if row is None:
                row = PolicyDraftRow(id=DRAFT, based_on=based_on or active.id, revision=0)
                session.add(row)
            row.document = policy.text()
            row.based_on = based_on or row.based_on
            row.revision += 1
            row.author = self._parts.security.identity.current().name
            row.updated_at = self._parts.clock()
            self._record_draft(session, "router.policy_draft_saved", row)
            return _draft(row)

    def discard_draft(self) -> None:
        with self._parts.session() as session:
            row = session.get(PolicyDraftRow, DRAFT)
            if row is not None:
                self._record_draft(session, "router.policy_draft_discarded", row)
                session.delete(row)

    # What is active

    def activate_draft(self, *, revision: int, reason: str) -> PolicyVersion:
        """All of it or nothing. Refused when another version became active since the draft
        was begun: then the person has not seen what the draft would undo."""
        reason = _checked_reason(reason)
        before = self.active()
        with self._parts.session() as session:
            draft = session.get(PolicyDraftRow, DRAFT)
            if draft is None or draft.revision != revision:
                raise PolicyChangedError(
                    "The draft was changed or discarded somewhere else in the meantime."
                )
            now = _active(session)
            if now is None or now.id != before.id or draft.based_on != now.id:
                raise PolicyChangedError(
                    "Another version became active since this draft was begun."
                )
            policy = RoutingPolicy.model_validate_json(draft.document)
            row = self._add(
                session, policy, reason, draft.based_on, self._parts.security.identity.current()
            )
            session.delete(draft)
            return self._activate(
                session,
                row,
                reason,
                before,
                self._parts.security.identity.current(),
                "router.policy_activated",
            )

    def replace_active(
        self, before: PolicyVersion, policy: RoutingPolicy, *, reason: str
    ) -> PolicyVersion:
        """What the app changes by itself, at the end of a move that a person has made. A
        draft that somebody has open stays, and its check then shows this change."""
        with self._parts.session() as session:
            now = _active(session)
            if now is None or now.id != before.id:
                raise PolicyChangedError("Another version became active in the meantime.")
            row = self._add(session, policy, reason, before.id, THE_APP)
            return self._activate(session, row, reason, before, THE_APP, "router.policy_activated")

    def return_to(self, version_id: str, *, reason: str) -> PolicyVersion:
        """Make an older version active again, exactly as it was."""
        reason = _checked_reason(reason)
        before = self.active()
        with self._parts.session() as session:
            row = _row(session, version_id)
            version = _version(row, None, before.id)
            version.intact()
            if version.is_active:
                return before
            return self._activate(
                session,
                row,
                reason,
                before,
                self._parts.security.identity.current(),
                "router.policy_returned",
            )

    # The activity log

    def _record_draft(self, session: Session, action: str, row: PolicyDraftRow) -> None:
        details: Details = {"based_on": row.based_on, "revision": row.revision}
        self._record(session, action, "draft", details, self._parts.security.identity.current())

    def _record(
        self, session: Session, action: str, object_id: str, details: Details, actor: Actor
    ) -> None:
        self._parts.security.audit.record(
            action, "policy", object_id, details, actor=actor, session=session
        )


def _checked_reason(reason: str) -> str:
    reason = " ".join(reason.split())
    if not reason or len(reason) > MAX_REASON:
        raise PolicyNotAllowedError(
            f"A change of the policy needs a reason of 1 to {MAX_REASON} characters.",
            next_step="Write in one sentence why you change it.",
        )
    return reason


def _row(session: Session, version_id: str) -> PolicyRow:
    row = session.get(PolicyRow, version_id)
    if row is None:
        raise RouterNotFoundError(f"There is no version of the policy with the ID {version_id}.")
    return row


def _active(session: Session) -> PolicyVersion | None:
    last = session.scalar(
        select(PolicyActivationRow).order_by(PolicyActivationRow.position.desc()).limit(1)
    )
    return _version(_row(session, last.policy_id), last, last.policy_id) if last else None


def _last_activations(session: Session) -> dict[str, PolicyActivationRow]:
    rows: Sequence[PolicyActivationRow] = session.scalars(
        select(PolicyActivationRow).order_by(PolicyActivationRow.position)
    ).all()
    return {row.policy_id: row for row in rows}


def _version(
    row: PolicyRow, activation: PolicyActivationRow | None, active_id: str
) -> PolicyVersion:
    policy = None
    if digest_of(row.document, row.number, row.author, row.reason) == row.digest:
        policy = RoutingPolicy.model_validate_json(row.document)
    version = PolicyVersion(
        id=row.id,
        number=row.number,
        policy=policy,
        author=row.author,
        reason=row.reason,
        based_on=row.based_on,
        created_at=row.created_at,
        digest=row.digest,
        is_active=row.id == active_id,
    )
    if activation is None:
        return version
    return replace(
        version,
        activated_at=activation.at,
        activated_by=activation.author,
        activation_reason=activation.reason,
    )


def _draft(row: PolicyDraftRow) -> PolicyDraft:
    return PolicyDraft(
        policy=RoutingPolicy.model_validate_json(row.document),
        based_on=row.based_on,
        revision=row.revision,
        author=row.author,
        updated_at=row.updated_at,
    )
