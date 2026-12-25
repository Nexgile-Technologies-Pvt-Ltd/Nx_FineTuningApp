"""Errands: what an agent wants to do, and does only after a person has said yes.

An errand holds one call, exactly as it will be sent. A yes counts for this call, once, and not for long. So an
agent cannot ask for a cheap run and then start another one.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Final

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.projects import LineAction, LineBlocker, LineHolding
from nx_engine.contracts.security import (
    Actor,
    ActorKind,
    AuditCategory,
    AuditResult,
    Security,
)
from nx_engine.core import db, registry
from nx_engine.core.errors import ConflictError, InvalidError, NotFoundError, RefusedError
from nx_engine.core.ids import new_id
from nx_engine.core.types import ContractModel, UtcDatetime, utc_now
from nx_engine.modules.api.models import ErrandRow

from . import rules
from .rules import ErrandKind
from .words import Words

WAITS: Final = timedelta(hours=24)
"""(proposed) So long an errand waits for a person."""
COUNTS: Final = timedelta(hours=1)
"""(proposed) So long after a yes the agent can send the call. The price can be another one tomorrow."""
MOST_WAITING: Final = 10
"""(proposed) More open errands of one agent would teach a person to say yes without reading."""
MOST_SHOWN: Final = 50
SCREEN: Final = "/api/agents"


class ErrandState(StrEnum):
    WAITING = "waiting"
    ALLOWED = "allowed"
    """A person said yes, and the agent has not done it yet."""
    REFUSED = "refused"
    DONE = "done"
    TOO_LATE = "too_late"
    """Nobody answered in time, or the agent did not use the yes in time."""


class Errand(ContractModel):
    """One thing that an agent wants to do."""

    id: str
    project_id: str
    agent: str
    kind: ErrandKind
    title: str
    facts: Sequence[str]
    state: ErrandState
    asked_at: UtcDatetime
    ends_at: UtcDatetime
    decided_at: UtcDatetime | None
    decided_by: str | None
    reason: str | None
    done_at: UtcDatetime | None
    place: str = SCREEN
    """The screen in the app where a person answers."""


class NotAnAgentError(RefusedError):
    code = "api.key_not_for_agents"
    title = "This key is for scripts"

    def __init__(self) -> None:
        super().__init__(
            "This key is for scripts. An agent needs a key of its own, so that the activity log names it.",
            next_step="Make a key for an agent in the app, under “API”.",
        )


class PersonNeededError(RefusedError):
    code = "api.person_needed"
    title = "An agent cannot do this"

    def __init__(self) -> None:
        super().__init__(
            "The key of an agent does not open this route.",
            next_step="Ask the person that you work for to do it in the app.",
        )


class AskFirstError(ConflictError):
    code = "api.ask_a_person_first"
    title = "A person has to say yes first"

    def __init__(self) -> None:
        super().__init__(
            "This costs money or deletes something, and no person has said yes to exactly this call.",
            next_step="Send the call as an errand, wait for the answer of a person, and send it then.",
        )


class NoYesNeededError(InvalidError):
    code = "api.no_yes_needed"

    def __init__(self) -> None:
        super().__init__(
            "An agent can do this without asking, or cannot do it at all.",
            next_step="Send the call itself. The answer says which of both it is.",
        )


class TooManyErrandsError(ConflictError):
    code = "api.too_many_errands"

    def __init__(self) -> None:
        super().__init__(
            f"{MOST_WAITING} errands of this agent wait for a person already.",
            next_step="Wait until somebody has answered them in the app.",
        )


class ErrandNotFoundError(NotFoundError):
    code = "api.errand_not_found"

    def __init__(self) -> None:
        super().__init__("This errand does not exist.", next_step="Go back to the list of errands.")


class ErrandClosedError(ConflictError):
    code = "api.errand_closed"

    def __init__(self, state: ErrandState) -> None:
        super().__init__(
            f"This errand has the state “{state.value.replace('_', ' ')}” already.",
            next_step="Load the page again.",
        )


class Errands:
    # --- the agent ---

    def add(self, project_id: str, digest: str, kind: ErrandKind, words: Words) -> Errand:
        """Ask a person. The same call again brings the errand that is there, also after a no."""
        agent = the_agent()
        now = utc_now()
        with db.session() as session:
            mine = session.scalars(
                sa.select(ErrandRow)
                .where(ErrandRow.agent_id == agent.id, ErrandRow.project_id == project_id)
                .where(ErrandRow.ends_at > now, ErrandRow.done_at.is_(None))
                .order_by(ErrandRow.id.desc())
            ).all()
            for row in mine:
                if row.digest == digest:
                    return _to_errand(row, now)
            if sum(row.decided_at is None for row in mine) >= MOST_WAITING:
                raise TooManyErrandsError
            row = ErrandRow(
                id=new_id(),
                project_id=project_id,
                agent_id=agent.id,
                agent=agent.name,
                kind=kind,
                digest=digest,
                title=words.title,
                facts=list(words.facts),
                asked_at=now,
                ends_at=now + WAITS,
                allowed=None,
                decided_at=None,
                decided_by=None,
                reason=None,
                done_at=None,
            )
            session.add(row)
            _note("api.errand_asked", row, session)
            return _to_errand(row, now)

    def use(self, digest: str) -> None:
        """Take the yes for this call. Raises `AskFirstError` when there is none that still counts."""
        agent, now = the_agent(), utc_now()
        with db.session() as session:
            row = session.scalar(
                sa.update(ErrandRow)
                .where(ErrandRow.agent_id == agent.id, ErrandRow.digest == digest)
                .where(ErrandRow.allowed.is_(True), ErrandRow.done_at.is_(None))
                .where(ErrandRow.ends_at > now)
                .values(done_at=now)
                .returning(ErrandRow)
            )
            if row is None:
                raise AskFirstError
            _note("api.errand_done", row, session)

    # --- a person ---

    def list(self, *, open_only: bool = False) -> Sequence[Errand]:
        """The newest first. On the team server only those of projects that the caller can see."""
        now = utc_now()
        query = sa.select(ErrandRow).order_by(ErrandRow.id.desc()).limit(MOST_SHOWN)
        if open_only:
            query = query.where(ErrandRow.decided_at.is_(None), ErrandRow.ends_at > now)
        with db.read_session() as session:
            return [_to_errand(row, now) for row in session.scalars(query)]

    def get(self, errand_id: str) -> Errand:
        with db.read_session() as session:
            return _to_errand(_row(session, errand_id), utc_now())

    def decide(self, errand_id: str, *, allow: bool, reason: str) -> Errand:
        now = utc_now()
        actor = registry.get(Security).identity.current()
        if actor.kind is not ActorKind.USER:
            raise PersonNeededError
        with db.session() as session:
            row = _row(session, errand_id)
            state = _state_of(row, now)
            if state is not ErrandState.WAITING:
                raise ErrandClosedError(state)
            row.allowed = allow
            row.decided_at = now
            row.decided_by = actor.name
            row.reason = " ".join(reason.split()) or None
            if allow:
                row.ends_at = now + COUNTS
            _note(
                "api.errand_decided",
                row,
                session,
                allowed=allow,
                category=AuditCategory.APPROVAL,
            )
            return _to_errand(row, now)

    # --- what `projects` asks before it deletes something ---

    module = "api"

    def project_blockers(self, _project_id: str, _action: LineAction) -> Sequence[LineBlocker]:
        return ()

    def project_holdings(self, project_id: str) -> Sequence[LineHolding]:
        with db.read_session() as session:
            count = session.scalar(
                sa.select(sa.func.count()).where(ErrandRow.project_id == project_id)
            )
        return [LineHolding(kind="errands of agents", count=count)] if count else []

    def delete_project(self, project_id: str) -> None:
        with db.session() as session:
            session.execute(sa.delete(ErrandRow).where(ErrandRow.project_id == project_id))


def the_agent() -> Actor:
    """Who is calling. Raises `NotAnAgentError` when it is no program with a key for agents."""
    actor = registry.get(Security).identity.current()
    if actor.kind is not ActorKind.AGENT:
        raise NotAnAgentError
    return actor


def digest_of(method: str, path: str, body: Any) -> str:
    """Says exactly which call it is. The order of the fields makes no difference."""
    whole = json.dumps([method, path, body], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(whole.encode()).hexdigest()


def kind_of(method: str, path: str, body: Any) -> tuple[rules.Found, ErrandKind]:
    """The route of a call that needs a yes. Raises `NoYesNeededError` for every other one."""
    found = rules.find(method, path)
    kind = rules.needs_a_yes(found.route, body) if found else None
    if found is None or kind is None:
        raise NoYesNeededError
    return found, kind


def _row(session: Session, errand_id: str) -> ErrandRow:
    row = session.get(ErrandRow, errand_id)
    if row is None:
        raise ErrandNotFoundError
    return row


def _state_of(row: ErrandRow, now: datetime) -> ErrandState:
    if row.done_at:
        return ErrandState.DONE
    if row.allowed is False:
        return ErrandState.REFUSED
    if row.ends_at <= now:
        return ErrandState.TOO_LATE
    return ErrandState.ALLOWED if row.allowed else ErrandState.WAITING


def _to_errand(row: ErrandRow, now: datetime) -> Errand:
    return Errand(
        id=row.id,
        project_id=row.project_id,
        agent=row.agent,
        kind=ErrandKind(row.kind),
        title=row.title,
        facts=row.facts,
        state=_state_of(row, now),
        asked_at=row.asked_at,
        ends_at=row.ends_at,
        decided_at=row.decided_at,
        decided_by=row.decided_by,
        reason=row.reason,
        done_at=row.done_at,
    )


def _note(
    action: str,
    row: ErrandRow,
    session: Session,
    *,
    allowed: bool | None = None,
    category: AuditCategory = AuditCategory.CHANGE,
) -> None:
    registry.get(Security).audit.record(
        action,
        "errand",
        row.id,
        {"agent": row.agent, "kind": row.kind, "what": row.title[:200], "reason": row.reason},
        project_id=row.project_id,
        category=category,
        result=AuditResult.REFUSED if allowed is False else AuditResult.SUCCEEDED,
        session=session,
    )
