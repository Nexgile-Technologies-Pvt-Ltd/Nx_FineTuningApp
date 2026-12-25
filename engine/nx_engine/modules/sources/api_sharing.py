"""Routes for who may see the documents of a source (SRC-6). ``api.py`` adds them to the others."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import cast

from fastapi import APIRouter
from pydantic import Field

from nx_engine.contracts.sources import (
    AccessState,
    Grant,
    Grantee,
    GranteeKind,
    GrantOrigin,
    Sources,
)
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, Page, UtcDatetime
from nx_engine.core.web import PageQuery
from nx_engine.modules.sources.service import SourcesService
from nx_engine.modules.sources.sharing import (
    MOST_ENTRIES,
    Audience,
    Entered,
    Identity,
    SharingOverview,
)

router = APIRouter()

_LOOK = {"x-right": "look"}
_SHOWN = 100
"""Grants of one list that go over the wire. The others are in the number."""


def _service() -> SourcesService:
    return cast(SourcesService, registry.get(Sources))


class GranteeInfo(ContractModel):
    """A person or a group with access at the source, or everybody."""

    id: Id
    kind: GranteeKind
    name: str
    mail: str | None
    login: str | None
    """Who this is at the login service of the company. Null as long as nobody knows it."""
    member_count: int | None
    """For a group whose members the source names."""
    is_gone: bool
    """The account or the group was deleted at the source."""


class GrantInfo(ContractModel):
    grantee: GranteeInfo
    origin: GrantOrigin
    through: str
    """The folder, site, space or page where this was set."""


class Gate(ContractModel):
    """One of these is enough to pass it."""

    grants: list[GrantInfo]
    count: int


class DocumentAccessInfo(ContractModel):
    """Who may see a document at its source. A person has to pass every gate."""

    document_id: Id
    state: AccessState
    gates: list[Gate]
    checked_at: UtcDatetime | None
    note: str | None
    """Why nobody knows it."""
    narrowed_at: UtcDatetime | None
    """Somebody who could see it before may not see it now."""


class SharedListInfo(ContractModel):
    """Documents with the same access."""

    count: int
    gates: list[Gate]
    is_by_hand: bool


class UnknownReason(ContractModel):
    message: str
    count: int


class SharingProblem(ContractModel):
    message: str
    next_step: str


class SourceSharing(ContractModel):
    """Who may see the documents of one source."""

    source_tells: bool
    """The source says it for each document."""
    needs_an_answer: bool
    """For some documents nobody knows it. A person should enter it before they are used."""
    audience: Audience
    """What a person entered. It counts where the source does not say it."""
    people: list[str]
    groups: list[str]
    known: int
    by_hand: int
    unknown: int
    reasons: list[UnknownReason]
    lists: list[SharedListInfo]
    """The ones with the most documents."""
    list_count: int
    open_matches: int
    """People and groups of whom nobody knows who they are at the login service."""
    narrowed: int
    checked_at: UtcDatetime | None
    problem: SharingProblem | None
    """The last sync could not ask the source. What was known before still counts."""


class NewSharing(ContractModel):
    """Who may see the documents whose source does not say it."""

    audience: Audience
    people: list[str] = Field(default_factory=list, max_length=MOST_ENTRIES)
    """Email addresses. Only with the audience `chosen`."""
    groups: list[str] = Field(default_factory=list, max_length=MOST_ENTRIES)

    def checked(self) -> Entered:
        return Entered.checked(self.audience, self.people, self.groups)


class IdentityInfo(ContractModel):
    grantee: GranteeInfo
    matched_by: str | None
    """Who said by hand who this is at the login service."""
    matched_at: UtcDatetime | None
    is_there: bool | None
    """Whether the login service knows them. Null when the app cannot ask it."""
    suggestion: str | None
    """A group of the login service with the same name. Only a person can confirm it."""


class NewMatch(ContractModel):
    login: str | None = Field(default=None, max_length=254)
    """The email address of a person, or the ID or name of a group. Null: nobody there."""
    undo: bool = False
    """Go back to what the app finds by itself."""


class NarrowedDocument(ContractModel):
    """A document that somebody could see before, and may not see now."""

    document_id: Id
    name: str
    path: str
    source_id: Id
    source_name: str
    at: UtcDatetime
    lost: list[str]
    """The people and groups without access now."""
    lost_count: int


class Settled(ContractModel):
    """A person has looked at what was made from these documents."""

    project_id: Id
    document_ids: list[Id] = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=280)
    as_of: UtcDatetime
    """When you loaded the list. Documents that fewer people may see since then stay on it."""


class SettledResult(ContractModel):
    done: int
    not_done: int


@router.get("/connections/{source_id}/access", openapi_extra=_LOOK)
def get_source_sharing(source_id: Id) -> SourceSharing:
    """Who may see the documents of a source, as far as the app knows."""
    service = _service()
    return _sharing(service.sharing.overview(service.get_source(source_id).id))


@router.put(
    "/connections/{source_id}/access",
    openapi_extra={"x-right": "build", "x-audit": ["sources.access_entered"]},
)
def enter_source_sharing(source_id: Id, body: NewSharing) -> SourceSharing:
    """Enter who may see the documents of a source that does not say it."""
    service = _service()
    source = service.get_source(source_id)
    service.sharing.enter(source.id, body.checked())
    return _sharing(service.sharing.overview(source.id))


@router.get("/connections/{source_id}/identities", openapi_extra=_LOOK)
def list_identities(source_id: Id, page: PageQuery, only_open: bool = False) -> Page[IdentityInfo]:
    """The people and groups with access to a document of a source, and who they are."""
    service = _service()
    found, cursor = service.sharing.identities(
        service.get_source(source_id).id, only_open=only_open, cursor=page.cursor, limit=page.limit
    )
    return Page(items=[_identity(one) for one in found], next_cursor=cursor)


@router.post(
    "/identities/{identity_id}/match",
    openapi_extra={"x-right": "build", "x-audit": ["sources.identity_matched"]},
)
def match_identity(identity_id: Id, body: NewMatch) -> IdentityInfo:
    """Say who a person or group at a source is at the login service of the company."""
    return _identity(_service().sharing.match(identity_id, body.login, undo=body.undo))


@router.get("/access/narrowed", openapi_extra=_LOOK)
def list_narrowed_documents(
    project_id: Id, page: PageQuery, source_id: Id | None = None
) -> Page[NarrowedDocument]:
    """Documents that fewer people may see than before. What was made from them needs a look."""
    found, cursor = _service().sharing.narrowed(
        project_id, source_id=source_id, cursor=page.cursor, limit=page.limit
    )
    items = [
        NarrowedDocument(
            document_id=one.document_id,
            name=one.name,
            path=one.path,
            source_id=one.source_id,
            source_name=one.source_name,
            at=one.at,
            lost=list(one.lost[:_SHOWN]),
            lost_count=len(one.lost),
        )
        for one in found
    ]
    return Page(items=items, next_cursor=cursor)


@router.post(
    "/access/narrowed/settle",
    openapi_extra={"x-right": "build", "x-audit": ["sources.narrowing_settled"]},
)
def settle_narrowed_documents(body: Settled) -> SettledResult:
    """Take documents off the list, because somebody has dealt with what was made from them."""
    done = _service().sharing.settle(body.project_id, body.document_ids, body.reason, body.as_of)
    return SettledResult(done=done, not_done=len(set(body.document_ids)) - done)


@router.get("/documents/{document_id}/access", openapi_extra=_LOOK)
def get_document_access(document_id: Id) -> DocumentAccessInfo:
    """Who may see a document at its source, and where they got the access."""
    found = _service().get_access([document_id])[document_id]
    return DocumentAccessInfo(
        document_id=document_id,
        state=found.state,
        gates=_gates(found.gates),
        checked_at=found.checked_at,
        note=found.note,
        narrowed_at=found.narrowed_at,
    )


def _sharing(found: SharingOverview) -> SourceSharing:
    return SourceSharing(
        source_tells=found.source_tells,
        needs_an_answer=found.needs_an_answer,
        audience=found.audience,
        people=list(found.people),
        groups=list(found.groups),
        known=found.known,
        by_hand=found.by_hand,
        unknown=found.unknown,
        reasons=[UnknownReason(message=it, count=count) for it, count in found.reasons.items()],
        lists=[
            SharedListInfo(count=it.count, gates=_gates(it.gates), is_by_hand=it.is_by_hand)
            for it in found.lists
        ],
        list_count=found.list_count,
        open_matches=found.open_matches,
        narrowed=found.narrowed,
        checked_at=found.checked_at,
        problem=SharingProblem(**found.problem) if found.problem else None,
    )


def _gates(gates: Iterable[Sequence[Grant]]) -> list[Gate]:
    return [
        Gate(
            grants=[
                GrantInfo(grantee=_grantee(it.grantee), origin=it.origin, through=it.through)
                for it in sorted(gate, key=_widest_first)[:_SHOWN]
            ],
            count=len(gate),
        )
        for gate in gates
    ]


_ORDER = [GranteeKind.ANYONE, GranteeKind.COMPANY, GranteeKind.GROUP, GranteeKind.PERSON]


def _widest_first(grant: Grant) -> tuple[int, str]:
    return _ORDER.index(grant.grantee.kind), grant.grantee.name.casefold()


def _grantee(found: Grantee) -> GranteeInfo:
    return GranteeInfo(
        id=found.id,
        kind=found.kind,
        name=found.name,
        mail=found.mail,
        login=found.login,
        member_count=len(found.members) if found.members is not None else None,
        is_gone=found.is_gone,
    )


def _identity(found: Identity) -> IdentityInfo:
    return IdentityInfo(
        grantee=_grantee(found.grantee),
        matched_by=found.matched_by,
        matched_at=found.matched_at,
        is_there=found.is_there,
        suggestion=found.suggestion,
    )


__all__ = ["router"]
