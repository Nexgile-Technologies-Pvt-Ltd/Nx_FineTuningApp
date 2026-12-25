"""Routes for admins: what each person may do and why, custom roles, and the labels of projects."""

from __future__ import annotations

from typing import Annotated, Self

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import Right
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, UtcDatetime
from nx_engine.modules.security.audit.routes import leaves
from nx_engine.modules.security.identity.custom_roles import KnownRole, Labels, Limits
from nx_engine.modules.security.identity.people import Access, Person, Reason
from nx_engine.modules.security.identity.provider import Refusal, words_for
from nx_engine.modules.security.identity.rights import TITLES, in_order, rights_of, title_of
from nx_engine.modules.security.identity.roles import key_of
from nx_engine.modules.security.identity.routes import ADMINS, Service

router = APIRouter()

# -- what may this person do, and why? --------------------------------------------------------- #


class PersonView(ContractModel):
    id: Id
    provider_id: Id
    name: str
    email: str | None
    signed_in_at: UtcDatetime | None
    """The last time. None: never."""
    listed_id: Id | None
    """In the list that the login service sends."""
    waits: bool
    """The login service switched them off once and on again. An admin has to say yes."""
    is_shared: bool
    """An admin said that several people use this account."""

    @classmethod
    def of(cls, person: Person) -> Self:
        return cls(
            id=person.id,
            provider_id=person.provider_id,
            name=person.name,
            email=person.email,
            signed_in_at=person.signed_in_at,
            listed_id=person.listed_id,
            waits=person.paused,
            is_shared=person.is_shared,
        )


class PeopleView(ContractModel):
    people: list[PersonView]
    there_are_more: bool
    """Search for a name to find the others."""
    waiting: list[PersonView]
    """Everybody who waits for an admin, whatever the search is."""


class RoleReason(ContractModel):
    """Because they are in this group, they have this role."""

    group: str
    role: str
    role_title: str
    rights: list[Right]
    everywhere: bool
    project_ids: list[Id]
    """Empty and not `everywhere`: no project fits the limits of this custom role."""

    @classmethod
    def of(cls, reason: Reason) -> Self:
        projects = sorted({it.project_id for it in reason.grants})
        role = reason.rule.role
        return cls(
            group=reason.group,
            role=key_of(role),
            role_title=title_of(role),
            rights=in_order(rights_of(role)),
            everywhere="" in projects,
            project_ids=[it for it in projects if it],
        )


class RightOfPerson(ContractModel):
    right: Right
    title: str
    everywhere: bool
    project_ids: list[Id]
    """Empty and not `everywhere`: they may not do this."""


class AccessView(ContractModel):
    person: PersonView
    refusal: Refusal | None
    """Why they cannot come in at all."""
    refusal_text: str | None
    groups: list[str]
    groups_at: UtcDatetime | None
    """The groups are from this sign-in, and may be others today. None: the login service sends
    them all the time."""
    reasons: list[RoleReason]
    rights: list[RightOfPerson]
    session_count: int

    @classmethod
    def of(cls, access: Access) -> Self:
        reaches = {right: access.reach(right) for right in Right}
        return cls(
            person=PersonView.of(access.person),
            refusal=access.refusal,
            refusal_text=words_for(access.refusal) if access.refusal else None,
            groups=list(access.groups),
            groups_at=access.groups_at,
            reasons=[RoleReason.of(it) for it in access.reasons],
            rights=[
                RightOfPerson(
                    right=right,
                    title=TITLES[right],
                    everywhere=reach.everywhere,
                    project_ids=sorted(reach.projects),
                )
                for right, reach in reaches.items()
            ],
            session_count=access.session_count,
        )


@router.get("/people", openapi_extra=ADMINS)
def list_people(service: Service, search: Annotated[str, Query(max_length=200)] = "") -> PeopleView:
    """Who has signed in here, and whom the login services have sent. 50 at most."""
    people, more = service.known.find(search)
    return PeopleView(
        people=[PersonView.of(it) for it in people],
        there_are_more=more,
        waiting=[PersonView.of(it) for it in service.known.waiting()],
    )


@router.get("/people/{person_id}/access", openapi_extra=ADMINS)
def get_access(service: Service, person_id: Id) -> AccessView:
    """What this person may do, and because of which groups and roles."""
    return AccessView.of(service.known.access(person_id))


@router.delete(
    "/people/{person_id}/sessions",
    status_code=204,
    openapi_extra=ADMINS | leaves("security.signed_out_everywhere"),
)
def sign_person_out(service: Service, person_id: Id) -> None:
    """End every session of this person. They can sign in again, if the login service lets them."""
    service.known.sign_out(person_id)


class SharedBody(ContractModel):
    is_shared: bool


@router.put(
    "/people/{person_id}/shared",
    status_code=204,
    openapi_extra=ADMINS | leaves("security.person_marked"),
)
def mark_as_shared(service: Service, person_id: Id, body: SharedBody) -> None:
    """Say whether several people use this account. The app then does not take it for one person, for
    example as the second person who approves a model."""
    service.known.mark_as_shared(person_id, body.is_shared)


# -- custom roles --------------------------------------------------------------------------------- #

Label = Annotated[str, Field(min_length=1, max_length=100)]


class CustomRoleBody(ContractModel):
    title: Annotated[str, Field(min_length=1, max_length=60)]
    rights: Annotated[list[Right], Field(max_length=len(Right))]
    business_units: Annotated[list[Label], Field(max_length=100)]
    data_classes: Annotated[list[Label], Field(max_length=100)]
    regions: Annotated[list[Label], Field(max_length=100)]
    """Only projects that fit all three lists. An empty list sets no limit."""

    def limits(self) -> Limits:
        return Limits(
            business_units=self.business_units,
            data_classes=self.data_classes,
            regions=self.regions,
        )


class CustomRoleView(CustomRoleBody):
    id: Id
    key: str
    """What a rule for a group has as its role."""
    made_by: str

    @classmethod
    def of(cls, known: KnownRole) -> Self:
        return cls(
            id=known.role.id,
            key=key_of(known.role),
            title=known.role.title,
            rights=in_order(known.role.rights),
            business_units=list(known.limits.business_units),
            data_classes=list(known.limits.data_classes),
            regions=list(known.limits.regions),
            made_by=known.made_by,
        )


@router.get("/custom-roles", openapi_extra=ADMINS)
def list_custom_roles(service: Service) -> list[CustomRoleView]:
    """The roles that admins of this server have made."""
    return [CustomRoleView.of(it) for it in service.custom_roles.all()]


@router.post(
    "/custom-roles", status_code=201, openapi_extra=ADMINS | leaves("security.custom_role_added")
)
def add_custom_role(service: Service, body: CustomRoleBody) -> CustomRoleView:
    """Make a role. It cannot have a right that whoever makes it does not have."""
    return CustomRoleView.of(service.custom_roles.add(body.title, body.rights, body.limits()))


@router.put(
    "/custom-roles/{role_id}", openapi_extra=ADMINS | leaves("security.custom_role_changed")
)
def change_custom_role(service: Service, role_id: Id, body: CustomRoleBody) -> CustomRoleView:
    """Change a role. It counts from the next request on, for everybody who has it."""
    return CustomRoleView.of(
        service.custom_roles.change(role_id, body.title, body.rights, body.limits())
    )


@router.delete(
    "/custom-roles/{role_id}",
    status_code=204,
    openapi_extra=ADMINS | leaves("security.custom_role_removed"),
)
def remove_custom_role(service: Service, role_id: Id) -> None:
    """Refused while a group has it. The answer names the groups."""
    service.custom_roles.remove(role_id)


# -- the labels of projects ---------------------------------------------------------------------------- #


class LabelsBody(ContractModel):
    data_class: Label | None = None
    region: Label | None = None


class ProjectLabels(LabelsBody):
    project_id: Id
    name: str
    business_unit: str


@router.get("/project-labels", openapi_extra=ADMINS)
def list_project_labels(service: Service) -> list[ProjectLabels]:
    """What the limits of custom roles look at, for each project."""
    labels = service.custom_roles.labels()
    return [
        ProjectLabels(
            project_id=it.id,
            name=it.name,
            business_unit=it.business_unit,
            data_class=labels.get(it.id, Labels()).data_class,
            region=labels.get(it.id, Labels()).region,
        )
        for it in registry.get(Projects).list_projects(include_archived=True)
    ]


@router.put(
    "/project-labels/{project_id}",
    status_code=204,
    openapi_extra=ADMINS | leaves("security.project_labelled"),
)
def set_project_labels(service: Service, project_id: Id, body: LabelsBody) -> None:
    """Say which class of data a project has, and in which region it is."""
    service.custom_roles.label(project_id, Labels(_clean(body.data_class), _clean(body.region)))


def _clean(text: str | None) -> str | None:
    return " ".join((text or "").split()) or None
