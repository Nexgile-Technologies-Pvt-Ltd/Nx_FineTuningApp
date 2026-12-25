"""Which role somebody has. It comes from their groups at the provider."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

import sqlalchemy as sa

from nx_engine.contracts.security import AuditCategory, SecurityError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.models import RoleRuleRow, Sessions

EVERY_PROJECT = ""


class Role(StrEnum):
    """The four roles of the requirements. What each may do is in one table (ADM-2)."""

    ADMIN = "admin"
    BUILDER = "builder"
    APPROVER = "approver"
    VIEWER = "viewer"


@dataclass(frozen=True, slots=True)
class Grant:
    role: Role
    project_id: str
    """Empty means every project."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RoleRule:
    id: str
    provider_id: str
    group: str
    role: Role
    project_id: str


class RoleRuleNotFoundError(SecurityError):
    code = "security.role_rule_not_found"
    next_step = "Load the page again. Somebody else may have removed it."


class RoleRuleExistsError(SecurityError):
    code = "security.role_rule_already_exists"
    next_step = "Choose another group, role or project."


class LastAdminError(SecurityError):
    """Without an admin nobody could change anything any more."""

    code = "security.last_admin_required"
    next_step = "First give another group the role Admin for the whole server."


class RoleRules:
    def __init__(self, sessions: Sessions, audit: AuditService) -> None:
        self._sessions = sessions
        self._audit = audit

    def all(self) -> Sequence[RoleRule]:
        with self._sessions.read_session() as session:
            rows = session.scalars(
                sa.select(RoleRuleRow).order_by(
                    RoleRuleRow.group_name, RoleRuleRow.role, RoleRuleRow.project_id
                )
            )
            return [_rule(row) for row in rows]

    def grants(self, provider_id: str, groups: Sequence[str]) -> Sequence[Grant]:
        """The roles of somebody who is in these groups."""
        if not groups:
            return ()
        wanted = set(groups)
        return sorted(
            {
                Grant(rule.role, rule.project_id)
                for rule in self.all()
                if rule.provider_id == provider_id and rule.group in wanted
            },
            key=lambda grant: (grant.project_id, grant.role),
        )

    def add(self, *, provider_id: str, group: str, role: Role, project_id: str) -> RoleRule:
        rule = RoleRule(
            id=new_id(), provider_id=provider_id, group=group, role=role, project_id=project_id
        )
        if any(_same(rule, it) for it in self.all()):
            raise RoleRuleExistsError("This group has this role already.")
        with self._sessions.session() as session:
            self._audit.record(
                "security.role_rule_added", "role_rule", rule.id, _details(rule),
                category=AuditCategory.SECURITY, project_id=project_id or None, session=session,
            )  # fmt: skip
            session.add(
                RoleRuleRow(
                    id=rule.id,
                    provider_id=provider_id,
                    group_name=group,
                    role=role.value,
                    project_id=project_id,
                    added_at=utc_now(),
                )
            )
        return rule

    def remove(self, rule_id: str, *, may_be_last: bool = False) -> None:
        rules = self.all()
        rule = next((it for it in rules if it.id == rule_id), None)
        if rule is None:
            raise RoleRuleNotFoundError("This rule does not exist any more.")
        if not may_be_last and is_admin_rule(rule) and sum(map(is_admin_rule, rules)) == 1:
            raise LastAdminError(
                f"“{rule.group}” is the last group whose members may manage this server."
            )
        with self._sessions.session() as session:
            self._audit.record(
                "security.role_rule_removed", "role_rule", rule.id, _details(rule),
                category=AuditCategory.SECURITY, project_id=rule.project_id or None,
                session=session,
            )  # fmt: skip
            session.execute(sa.delete(RoleRuleRow).where(RoleRuleRow.id == rule_id))


def is_admin_rule(rule: RoleRule) -> bool:
    return rule.role is Role.ADMIN and rule.project_id == EVERY_PROJECT


def manages_the_server(grants: Sequence[Grant]) -> bool:
    return Grant(Role.ADMIN, EVERY_PROJECT) in grants


def _same(first: RoleRule, second: RoleRule) -> bool:
    return (first.provider_id, first.group, first.role, first.project_id) == (
        second.provider_id, second.group, second.role, second.project_id,
    )  # fmt: skip


def _details(rule: RoleRule) -> dict[str, str]:
    return {
        "group": rule.group,
        "role": rule.role.value,
        "projects": rule.project_id or "all",
        "provider_id": rule.provider_id,
    }


def _rule(row: RoleRuleRow) -> RoleRule:
    return RoleRule(
        id=row.id,
        provider_id=row.provider_id,
        group=row.group_name,
        role=Role(row.role),
        project_id=row.project_id,
    )
