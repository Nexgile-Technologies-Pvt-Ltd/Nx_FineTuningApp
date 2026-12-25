"""Agents, their addresses and their keys."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.router import Agent, RouterError, RouterNotFoundError
from nx_engine.contracts.security import AuditCategory, Details
from nx_engine.core.ids import new_id
from nx_engine.modules.router.keys import digest_of, new_key, slug_of
from nx_engine.modules.router.models import AgentRow, KeyRow
from nx_engine.modules.router.parts import Parts

MAX_NAME = 200


class AgentNotAllowedError(RouterError):
    code = "router.agent_not_allowed"
    status = 422
    next_step = "Correct the fields and save again."


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentValues:
    """What a person can change about an agent. Its address is not among it."""

    name: str
    model: str | None = None
    data_class: str | None = None
    region: str | None = None
    user_group: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class KeyInfo:
    """What the app may show about a key. The key itself is not known any more."""

    id: str
    agent_id: str
    ending: str
    is_test: bool
    tasks: tuple[str, ...] | None
    """The only tasks this key is for. None means every task."""
    created_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None


class Agents:
    def __init__(self, parts: Parts) -> None:
        self._parts = parts

    def rows(self, project_id: str | None = None) -> Sequence[AgentRow]:
        """Without the archived ones, in the order in which they were added."""
        query = select(AgentRow).where(AgentRow.archived_at.is_(None)).order_by(AgentRow.id)
        if project_id is not None:
            query = query.where(AgentRow.project_id == project_id)
        with self._parts.read_session() as session:
            return session.scalars(query).all()

    def with_archived(self) -> dict[str, AgentRow]:
        """Every agent there ever was, for names in an old policy."""
        with self._parts.read_session() as session:
            return {row.id: row for row in session.scalars(select(AgentRow))}

    def get(self, agent_id: str) -> AgentRow:
        with self._parts.read_session() as session:
            return _find(session, agent_id)

    def add(self, project_id: str, values: AgentValues) -> AgentRow:
        self._parts.projects.get(project_id)
        name = _checked_name(values.name)
        with self._parts.session() as session:
            row = AgentRow(
                id=new_id(),
                slug=_free_slug(session, slug_of(name)),
                name=name,
                project_id=project_id,
                model=values.model,
                data_class=values.data_class or None,
                region=values.region or None,
                user_group=values.user_group or None,
                created_at=self._parts.clock(),
            )
            session.add(row)
            self._record(session, "router.agent_added", row, {"address_part": row.slug})
        return row

    def change(self, agent_id: str, values: AgentValues) -> AgentRow:
        """Everything except the address."""
        name = _checked_name(values.name)
        with self._parts.session() as session:
            row = _find(session, agent_id)
            before = _details(row)
            row.name, row.model = name, values.model
            row.data_class = values.data_class or None
            row.region, row.user_group = values.region or None, values.user_group or None
            changed = {k: v for k, v in _details(row).items() if v != before[k]}
            if changed:
                earlier = {f"{k}_before": before[k] for k in changed}
                self._record(session, "router.agent_changed", row, changed | earlier)
        return row

    def archive(self, agent_id: str) -> None:
        """Its keys stop working. Its address is never given to another agent."""
        with self._parts.session() as session:
            row = _find(session, agent_id)
            if row.archived_at is None:
                row.archived_at = self._parts.clock()
                self._record(session, "router.agent_archived", row, {})

    # Keys

    def keys(self, agent_id: str | None = None) -> Sequence[KeyInfo]:
        query = select(KeyRow).order_by(KeyRow.id.desc())
        if agent_id is not None:
            query = query.where(KeyRow.agent_id == agent_id)
        with self._parts.read_session() as session:
            return [_key_info(row) for row in session.scalars(query)]

    def key_rows(self) -> Sequence[KeyRow]:
        """The keys that count now, for the gateway."""
        with self._parts.read_session() as session:
            return session.scalars(
                select(KeyRow)
                .join(AgentRow, AgentRow.id == KeyRow.agent_id)
                .where(KeyRow.revoked_at.is_(None), AgentRow.archived_at.is_(None))
                .order_by(KeyRow.id)
            ).all()

    def add_key(
        self,
        agent_id: str,
        *,
        expires_at: datetime | None = None,
        is_test: bool = False,
        tasks: Sequence[str] | None = None,
    ) -> tuple[KeyInfo, str]:
        """The second value is the key. It is shown once, and stored nowhere."""
        now = self._parts.clock()
        if expires_at is not None and expires_at <= now:
            raise AgentNotAllowedError(
                "The key would end before it starts.", next_step="Choose a later day."
            )
        key = new_key()
        with self._parts.session() as session:
            agent = _find(session, agent_id)
            row = KeyRow(
                id=new_id(),
                agent_id=agent.id,
                digest=digest_of(key),
                ending=key[-4:],
                is_test=is_test,
                tasks=json.dumps(list(dict.fromkeys(tasks))) if tasks is not None else None,
                created_at=now,
                expires_at=expires_at,
            )
            session.add(row)
            details = {
                "key_ending": row.ending,
                "expires_at": expires_at.isoformat() if expires_at else None,
                "is_test": is_test,
                "tasks": ", ".join(tasks)[:300] if tasks is not None else None,
            }
            self._record(
                session, "router.key_issued", agent, details, AuditCategory.SECURITY, row.id
            )
        return _key_info(row), key

    def revoke_key(self, key_id: str) -> KeyInfo:
        with self._parts.session() as session:
            row = session.get(KeyRow, key_id)
            if row is None:
                raise RouterNotFoundError(f"There is no key with the ID {key_id}.")
            if row.revoked_at is None:
                row.revoked_at = self._parts.clock()
                agent = session.get_one(AgentRow, row.agent_id)
                self._record(
                    session,
                    "router.key_revoked",
                    agent,
                    {"key_ending": row.ending},
                    AuditCategory.SECURITY,
                    row.id,
                )
        return _key_info(row)

    def _record(
        self,
        session: Session,
        action: str,
        agent: AgentRow,
        details: Details,
        category: AuditCategory = AuditCategory.CHANGE,
        key_id: str | None = None,
    ) -> None:
        self._parts.security.audit.record(
            action,
            "agent_key" if key_id else "agent",
            key_id or agent.id,
            {"agent_name": agent.name, **details},
            category=category,
            project_id=agent.project_id,
            session=session,
        )


def as_agent(row: AgentRow, gateway_address: str) -> Agent:
    return Agent(
        id=row.id,
        name=row.name,
        project_id=row.project_id,
        address=f"{gateway_address}/agents/{row.slug}/v1",
        created_at=row.created_at,
        archived_at=row.archived_at,
    )


def _find(session: Session, agent_id: str) -> AgentRow:
    row = session.get(AgentRow, agent_id)
    if row is None:
        raise RouterNotFoundError(f"There is no agent with the ID {agent_id}.")
    return row


def _free_slug(session: Session, wanted: str) -> str:
    """Archived agents count too. An old program must never reach another agent."""
    taken = set(session.scalars(select(AgentRow.slug).where(AgentRow.slug.startswith(wanted))))
    number, slug = 1, wanted
    while slug in taken:
        number += 1
        slug = f"{wanted}-{number}"
    return slug


def _checked_name(name: str) -> str:
    name = " ".join(name.split())
    if not name or len(name) > MAX_NAME:
        raise AgentNotAllowedError(
            f"The name of an agent has from 1 to {MAX_NAME} characters.",
            next_step="Enter another name.",
        )
    return name


def _details(row: AgentRow) -> dict[str, str | None]:
    return {
        "name": row.name,
        "model": row.model,
        "data_class": row.data_class,
        "region": row.region,
        "user_group": row.user_group,
    }


def tasks_of(row: KeyRow) -> tuple[str, ...] | None:
    return tuple(json.loads(row.tasks)) if row.tasks is not None else None


def _key_info(row: KeyRow) -> KeyInfo:
    return KeyInfo(
        id=row.id,
        agent_id=row.agent_id,
        ending=row.ending,
        is_test=row.is_test,
        tasks=tasks_of(row),
        created_at=row.created_at,
        expires_at=row.expires_at,
        revoked_at=row.revoked_at,
    )
