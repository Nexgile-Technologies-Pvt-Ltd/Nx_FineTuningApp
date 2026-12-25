"""Roles that admins make from the rights of the app, for the few customers who need them (ADM-8).

A custom role can have limits: business units, data classes and regions. The business unit of a
project is in the project itself. The data class and the region are labels that admins set here. A
role with limits covers the projects that fit all of them at this moment, and a project without a
label fits no limit for it.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.projects import Project, Projects
from nx_engine.contracts.security import AuditCategory, Right, RightRequiredError, SecurityError
from nx_engine.core import registry
from nx_engine.core.errors import NotFoundError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.identity.rights import ROLE_TITLES, TITLES, in_order, reach_of
from nx_engine.modules.security.identity.roles import EVERY_PROJECT, CustomRole, Grant, key_of
from nx_engine.modules.security.models import CustomRoleRow, ProjectLabelRow, RoleRuleRow, Sessions

MOST_NAMED = 10


class CustomRoleNotFoundError(SecurityError):
    code = "security.custom_role_not_found"
    next_step = "Load the page again. Somebody else may have removed it."


class CustomRoleExistsError(SecurityError):
    code = "security.custom_role_already_exists"
    next_step = "Choose another name."


class CustomRoleInUseError(SecurityError):
    code = "security.custom_role_in_use"
    next_step = "First take this role away from these groups, or give them another one."


class CustomRoleNotValidError(SecurityError):
    code = "security.custom_role_not_valid"
    next_step = "Choose at least one right."


class ProjectNotKnownError(NotFoundError):
    code = "security.project_not_found"


@dataclass(frozen=True, slots=True, kw_only=True)
class Limits:
    """An empty one sets no limit."""

    business_units: Sequence[str] = ()
    data_classes: Sequence[str] = ()
    regions: Sequence[str] = ()

    def __bool__(self) -> bool:
        return bool(self.business_units or self.data_classes or self.regions)

    def fit(self, project: Project, labels: Labels) -> bool:
        return (
            _fits(self.business_units, project.business_unit)
            and _fits(self.data_classes, labels.data_class)
            and _fits(self.regions, labels.region)
        )


@dataclass(frozen=True, slots=True)
class Labels:
    data_class: str | None = None
    region: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class KnownRole:
    role: CustomRole
    limits: Limits
    made_by: str


class CustomRoles:
    def __init__(self, sessions: Sessions, audit: AuditService) -> None:
        self._sessions = sessions
        self._audit = audit
        self.also_used_by: Callable[[CustomRole], Sequence[str]] = lambda _: ()
        """The names of the service accounts that have a role."""

    # -- the roles ------------------------------------------------------------------------- #

    def all(self) -> Sequence[KnownRole]:
        with self._sessions.read_session() as session:
            rows = session.scalars(sa.select(CustomRoleRow).order_by(CustomRoleRow.title))
            return [_known(row) for row in rows]

    def get(self, role_id: str) -> KnownRole:
        with self._sessions.read_session() as session:
            return _known(_row(session, role_id))

    def add(self, title: str, rights: Collection[Right], limits: Limits) -> KnownRole:
        me = who.current()
        with self._sessions.session() as session:
            row = CustomRoleRow(id=new_id(), made_by=me.name, made_at=utc_now())
            self._write(session, row, title, rights, limits)
            self._note(session, "security.custom_role_added", row)
            session.add(row)
            return _known(row)

    def change(
        self, role_id: str, title: str, rights: Collection[Right], limits: Limits
    ) -> KnownRole:
        """It counts from the next request on, for everybody who has the role."""
        with self._sessions.session() as session:
            row = _row(session, role_id, lock=True)
            self._write(session, row, title, rights, limits)
            self._note(session, "security.custom_role_changed", row)
            return _known(row)

    def remove(self, role_id: str) -> None:
        with self._sessions.session() as session:
            row = _row(session, role_id, lock=True)
            groups = session.scalars(
                sa.select(RoleRuleRow.group_name)
                .where(RoleRuleRow.role == key_of(_known(row).role))
                .distinct()
                .order_by(RoleRuleRow.group_name)
            ).all()
            if groups:
                raise CustomRoleInUseError(
                    f"{'One group has' if len(groups) == 1 else f'{len(groups)} groups have'} the "
                    f"role “{row.title}”: {_some(groups)}."
                )
            if accounts := self.also_used_by(_known(row).role):
                raise CustomRoleInUseError(
                    f"{'A service account has' if len(accounts) == 1 else 'Service accounts have'} "
                    f"the role “{row.title}”: {_some(accounts)}."
                )
            self._note(session, "security.custom_role_removed", row)
            session.delete(row)

    def _write(
        self,
        session: Session,
        row: CustomRoleRow,
        title: str,
        rights: Collection[Right],
        limits: Limits,
    ) -> None:
        title = " ".join(title.split())
        if not rights:
            raise CustomRoleNotValidError("A role without rights lets nobody do anything.")
        # Whoever may do something in a project has to see the project.
        rights = {Right.LOOK, *rights}
        _check_own_rights(rights)
        taken = session.scalars(sa.select(CustomRoleRow.title).where(CustomRoleRow.id != row.id))
        if title.casefold() in {it.casefold() for it in (*ROLE_TITLES.values(), *taken)}:
            raise CustomRoleExistsError(f"There is a role “{title}” already.")
        row.title = title
        row.rights = json.dumps(in_order(rights))
        row.business_units = _list(limits.business_units)
        row.data_classes = _list(limits.data_classes)
        row.regions = _list(limits.regions)

    def _note(self, session: Session, action: str, row: CustomRoleRow) -> None:
        known = _known(row)
        limits = known.limits
        self._audit.record(
            action, "custom_role", row.id,
            {
                "title": row.title, "rights": ", ".join(in_order(known.role.rights)),
                "business_units": ", ".join(limits.business_units) or None,
                "data_classes": ", ".join(limits.data_classes) or None,
                "regions": ", ".join(limits.regions) or None,
            },
            category=AuditCategory.SECURITY, session=session,
        )  # fmt: skip

    # -- where a role counts ------------------------------------------------------------------ #

    def spread(self, role: CustomRole, project_id: str) -> Sequence[Grant]:
        """What this role gives in this project, or in every project."""
        limits = self.get(role.id).limits
        if not limits:
            return [Grant(role, project_id)]
        labels = self.labels()
        return [
            Grant(role, project.id)
            for project in _projects()
            if project_id in (EVERY_PROJECT, project.id)
            and limits.fit(project, labels.get(project.id, Labels()))
        ]

    # -- the labels of projects ------------------------------------------------------------------ #

    def labels(self) -> Mapping[str, Labels]:
        with self._sessions.read_session() as session, who.acting(None):
            rows = session.scalars(sa.select(ProjectLabelRow))
            return {row.project_id: Labels(row.data_class, row.region) for row in rows}

    def label(self, project_id: str, labels: Labels) -> None:
        who.not_in_an_emergency()  # a label can widen a role that may approve
        if project_id not in {it.id for it in _projects()}:
            raise ProjectNotKnownError(
                "This project does not exist any more.", next_step="Load the page again."
            )
        with self._sessions.session() as session:
            self._audit.record(
                "security.project_labelled", "project", project_id,
                {"data_class": labels.data_class, "region": labels.region},
                category=AuditCategory.SECURITY, project_id=project_id, session=session,
            )  # fmt: skip
            row = session.get(ProjectLabelRow, project_id)
            if row is None:
                row = ProjectLabelRow(project_id=project_id)
                session.add(row)
            row.data_class, row.region = labels.data_class, labels.region


def _projects() -> Sequence[Project]:
    """All of them, whoever asks: which ones a person may see is what we work out here."""
    with who.acting(None):
        return registry.get(Projects).list_projects(include_archived=True)


def _check_own_rights(rights: Collection[Right]) -> None:
    caller = who.caller()
    if caller is None:
        return
    missing = [it for it in in_order(rights) if not reach_of(caller.grants, it).everywhere]
    if missing:
        named = "; ".join(f"“{TITLES[it]}”" for it in missing)
        raise RightRequiredError(
            f"Nobody can make a role that may do more than they may do themselves. You do not have "
            f"this for every project: {named}.",
            next_step="Leave it out, or ask somebody who has these rights and is an Admin.",
        )


def _row(session: Session, role_id: str, *, lock: bool = False) -> CustomRoleRow:
    if row := session.get(CustomRoleRow, role_id, with_for_update=lock):
        return row
    raise CustomRoleNotFoundError("This role does not exist any more.")


def _known(row: CustomRoleRow) -> KnownRole:
    return KnownRole(
        role=CustomRole(row.id, row.title, frozenset(map(Right, json.loads(row.rights)))),
        limits=Limits(
            business_units=tuple(json.loads(row.business_units)),
            data_classes=tuple(json.loads(row.data_classes)),
            regions=tuple(json.loads(row.regions)),
        ),
        made_by=row.made_by,
    )


def _fits(allowed: Sequence[str], value: str | None) -> bool:
    return not allowed or (value is not None and _key(value) in map(_key, allowed))


def _key(value: str) -> str:
    return " ".join(value.split()).casefold()


def _list(values: Sequence[str]) -> str:
    """Without empty ones, and without the same one twice."""
    kept = {_key(it): " ".join(it.split()) for it in values if it.strip()}
    return json.dumps(sorted(kept.values()), ensure_ascii=False)


def _some(names: Sequence[str]) -> str:
    more = len(names) - MOST_NAMED
    named = ", ".join(f"“{it}”" for it in names[:MOST_NAMED])
    return f"{named} and {more} more" if more > 0 else named
