"""Routes for service accounts. An admin adds, changes and ends them, and the owner makes the keys."""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated, Self

from fastapi import APIRouter
from pydantic import AfterValidator, Field

from nx_engine.contracts.projects import Projects
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, UtcDatetime, utc_now
from nx_engine.modules.security.audit.routes import leaves
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.identity.rights import MARK, title_of
from nx_engine.modules.security.identity.roles import key_of
from nx_engine.modules.security.identity.routes import ADMINS, ONE_LINE, Service
from nx_engine.modules.security.identity.service_accounts import (
    LONGEST,
    NewKey,
    ServiceAccount,
    ServiceKey,
)

router = APIRouter(prefix="/service-accounts")
OWNERS = {MARK: "everyone"}
"""Everybody who is signed in, and only for the accounts for which they answer."""


class ServiceKeyView(ContractModel):
    id: Id
    ending: str
    """The last four letters. The app does not have the rest."""
    made_by: str
    made_at: UtcDatetime
    ends_at: UtcDatetime
    taken_back: bool
    used_at: UtcDatetime | None
    works: bool

    @classmethod
    def of(cls, key: ServiceKey) -> Self:
        return cls(
            id=key.id,
            ending=key.ending,
            made_by=key.made_by,
            made_at=key.made_at,
            ends_at=key.ends_at,
            taken_back=key.taken_back_at is not None,
            used_at=key.used_at,
            works=key.works(utc_now()),
        )


class ServiceAccountView(ContractModel):
    id: Id
    name: str
    what_for: str
    role: str | None
    role_title: str
    project_id: Id
    project: str
    ends_at: UtcDatetime
    has_ended: bool
    owner_id: Id
    owner: str
    stops_at: UtcDatetime | None
    """Nobody answers for it any more, so its keys stop working then. None: all is well."""
    made_by: str
    made_at: UtcDatetime
    used_at: UtcDatetime | None
    is_unused: bool
    """Nobody used it for a long time, so maybe nobody needs it."""
    is_mine: bool
    """Whoever asks is the owner, and can make keys."""
    keys: list[ServiceKeyView]

    @classmethod
    def of(cls, account: ServiceAccount, projects: dict[str, str]) -> Self:
        now = utc_now()
        return cls(
            id=account.id,
            name=account.name,
            what_for=account.what_for,
            role=key_of(account.role) if account.role else None,
            role_title=title_of(account.role) if account.role else "A role that is gone",
            project_id=account.project_id,
            project=projects.get(account.project_id, "A project that is gone"),
            ends_at=account.ends_at,
            has_ended=now >= account.ends_at,
            owner_id=account.owner_id,
            owner=account.owner,
            stops_at=account.stops_at,
            made_by=account.made_by,
            made_at=account.made_at,
            used_at=account.used_at,
            is_unused=account.is_unused(now),
            is_mine=account.owner_id == who.current().id,
            keys=[ServiceKeyView.of(it) for it in account.keys],
        )


class ServiceAccountsView(ContractModel):
    accounts: list[ServiceAccountView]
    longest_days: int
    """An account or a key ends at most so many days from now."""


def _one_line(text: str) -> str:
    return " ".join(text.split())


Name = Annotated[
    str, Field(min_length=1, max_length=60, pattern=ONE_LINE), AfterValidator(_one_line)
]


class ServiceAccountChange(ContractModel):
    name: Name
    what_for: Annotated[str, Field(max_length=500)] = ""
    role: Annotated[str, Field(min_length=1, max_length=100)]
    ends_at: UtcDatetime
    owner_id: Id


class NewServiceAccount(ServiceAccountChange):
    project_id: Id


class NewServiceKey(ContractModel):
    ends_at: UtcDatetime
    """There is no key without an end."""


class ReplacedServiceKey(NewServiceKey):
    old_stops_in_days: Annotated[int, Field(ge=0, le=30)] = 7
    """(proposed) So long the old key goes on, so that the program can change without a break."""


class NewServiceKeyView(ContractModel):
    token: str
    """The app shows it now, and never again."""
    key: ServiceKeyView

    @classmethod
    def of(cls, new: NewKey) -> Self:
        return cls(token=new.token, key=ServiceKeyView.of(new.key))


def _projects() -> dict[str, str]:
    known = registry.get(Projects).list_projects(include_archived=True)
    return {it.id: it.name for it in known}


@router.get("", openapi_extra=OWNERS)
def list_service_accounts(service: Service) -> ServiceAccountsView:
    """The programs that work here without a person. Admins see them all, and everybody else those for
    which they answer."""
    projects = _projects()
    return ServiceAccountsView(
        accounts=[ServiceAccountView.of(it, projects) for it in service.service_accounts.mine()],
        longest_days=LONGEST.days,
    )


@router.post("", status_code=201, openapi_extra=ADMINS | leaves("security.service_account_added"))
def add_service_account(service: Service, body: NewServiceAccount) -> ServiceAccountView:
    """Let a program work in one project until a day. It comes in with a key that its owner makes."""
    account = service.service_accounts.add(
        name=body.name, what_for=body.what_for, role=body.role, project_id=body.project_id,
        ends_at=body.ends_at, owner_id=body.owner_id,
    )  # fmt: skip
    return ServiceAccountView.of(account, _projects())


@router.put("/{account_id}", openapi_extra=ADMINS | leaves("security.service_account_changed"))
def change_service_account(
    service: Service, account_id: Id, body: ServiceAccountChange
) -> ServiceAccountView:
    """It counts from the next request of the program on. Its keys stay."""
    account = service.service_accounts.change(
        account_id, name=body.name, what_for=body.what_for, role=body.role, ends_at=body.ends_at,
        owner_id=body.owner_id,
    )  # fmt: skip
    return ServiceAccountView.of(account, _projects())


@router.post(
    "/{account_id}/end",
    status_code=204,
    openapi_extra=ADMINS | leaves("security.service_account_ended"),
)
def end_service_account(service: Service, account_id: Id) -> None:
    """All its keys stop working now. It stays in the list."""
    service.service_accounts.end(account_id)


@router.post(
    "/{account_id}/keys",
    status_code=201,
    openapi_extra=OWNERS | leaves("security.service_key_made"),
)
def add_service_key(service: Service, account_id: Id, body: NewServiceKey) -> NewServiceKeyView:
    """Make a key. Only this answer has it."""
    return NewServiceKeyView.of(service.service_accounts.add_key(account_id, body.ends_at))


@router.post(
    "/{account_id}/keys/{key_id}/replace",
    status_code=201,
    openapi_extra=OWNERS | leaves("security.service_key_replaced"),
)
def replace_service_key(
    service: Service, account_id: Id, key_id: Id, body: ReplacedServiceKey
) -> NewServiceKeyView:
    """Make a new key. The old one goes on for some days, so that the program has no break."""
    new = service.service_accounts.replace_key(
        account_id, key_id, body.ends_at, timedelta(days=body.old_stops_in_days)
    )
    return NewServiceKeyView.of(new)


@router.delete(
    "/{account_id}/keys/{key_id}",
    status_code=204,
    openapi_extra=OWNERS | leaves("security.service_key_taken_back"),
)
def take_service_key_back(service: Service, account_id: Id, key_id: Id) -> None:
    """The key stops working now."""
    service.service_accounts.take_back(account_id, key_id)
