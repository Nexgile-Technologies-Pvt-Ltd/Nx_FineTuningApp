"""Routes for what is held back as unusual. ``api.py`` adds them to the others."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast
from urllib.parse import quote

from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from pydantic import Field

from nx_engine.contracts.sources import Sources
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, Page, UtcDatetime
from nx_engine.core.web import PageQuery
from nx_engine.modules.sources.api_review import GroupResult
from nx_engine.modules.sources.held import HeldState
from nx_engine.modules.sources.holding import (
    MAX_LIMIT_OF_CHANGES,
    Batch,
    Change,
    HeldDocument,
    HoldAction,
    Settings,
)
from nx_engine.modules.sources.preview import type_label
from nx_engine.modules.sources.service import SourcesService
from nx_engine.modules.sources.unusual import LEAST_LEFT, TITLES, HoldCode

router = APIRouter()

_SHOWN = 10
"""People and types of a batch. The others are in the number."""


def _service() -> SourcesService:
    return cast(SourcesService, registry.get(Sources))


_LOOK = {"x-right": "look"}
_READ = {"x-right": "read_content"}


class ActivePerson(ContractModel):
    name: str | None
    """Null when the source does not say who it was."""
    count: int
    is_approved: bool


class ActiveType(ContractModel):
    label: str
    count: int


class SyncActivity(ContractModel):
    """How much a sync brought, beside what is normal at its source."""

    is_first: bool
    """There was nothing to compare with. The app took over the people and the types."""
    brought: int
    """New and changed documents."""
    held: int
    limit: int
    """More than this in 24 hours is unusual here."""
    checks_volume: bool
    usual: float
    """New and changed documents on a usual day with changes. 0 when it is not known yet."""
    busiest: int
    """The day with the most of them, in the last 90 days."""
    days: int
    """Days with changes in the last 90 days."""
    last_day: int
    """Let in during the 24 hours before this sync."""
    documents: int
    """Documents of the source before this sync."""
    people: list[ActivePerson]
    people_count: int
    types: list[ActiveType]


class HeldReason(ContractModel):
    code: str
    title: str
    message: str


class HeldReasonCount(ContractModel):
    code: str
    title: str
    count: int


class HeldType(ActiveType):
    is_known: bool
    """This source had files of this type before."""


class HeldBatch(ContractModel):
    """What one sync brought and what still waits for a decision."""

    source_id: str
    source_name: str
    sync_id: str
    started_at: UtcDatetime
    waiting: int
    replaces: int
    """So many of them have an earlier version, which stays in use."""
    reasons: list[HeldReasonCount]
    people: list[ActivePerson]
    people_count: int
    types: list[HeldType]
    activity: SyncActivity | None


class HeldOverview(ContractModel):
    waiting: int
    batches: list[HeldBatch]
    as_of: UtcDatetime
    """Send this with a decision, so that it is only about what you have seen."""


class HeldInfo(ContractModel):
    """One held version of a document."""

    id: str
    document_id: str
    source_id: str
    sync_id: str
    name: str
    path: str
    url: str | None
    """Opens the file at its source."""
    version: int
    previous_version: int | None
    """This version stays in use until somebody has decided."""
    media_type: str
    type_label: str
    size_bytes: int
    modified_at: UtcDatetime | None
    changed_by: str | None
    """The name of who made this version, as the source gives it."""
    reasons: list[HeldReason]
    share_left: float | None
    """How much of the earlier text is still in this version, from 0 to 1."""
    has_text: bool
    """The app has read it already, so a person can compare the two texts."""
    state: HeldState
    held_at: UtcDatetime
    can_decide: bool
    """Also true for a rejected version that is still the newest one at the source."""
    decided_at: UtcDatetime | None
    decided_by: str | None
    decision_reason: str | None


class HoldDecision(ContractModel):
    """Give `held_ids` for some documents of a batch. Without them, it is about all of it."""

    project_id: str
    sync_id: Id
    action: HoldAction
    reason: str
    as_of: UtcDatetime
    held_ids: list[Id] = Field(default_factory=list, max_length=1000)
    approve_people: bool = False
    """Files that these people change later are not held for that reason any more."""
    approve_types: bool = False


class KnownPerson(ContractModel):
    key: str = Field(max_length=500)
    """Their ID at the source."""
    name: str = Field(max_length=500)


class KnownType(ContractModel):
    media_type: str = Field(max_length=200)
    label: str


class HoldingInfo(ContractModel):
    """What counts as unusual at one source, and what is normal there."""

    check_people: bool | None
    """Null for automatic: as soon as the source has said who changes its files."""
    is_checking_people: bool
    people: list[KnownPerson]
    other_people: list[KnownPerson]
    """Their files were held back, and they are not approved."""
    check_types: bool
    types: list[KnownType]
    other_types: list[KnownType]
    check_volume: bool
    volume_limit: int | None
    """Null for automatic, see `limit_now`."""
    limit_now: int
    check_rewrites: bool
    least_left: float
    """A new version is held back when less of the earlier text is left, from 0 to 1."""
    is_first: bool
    """The next sync has nothing to compare with, so it teaches the app what is normal."""
    documents: int
    usual: float
    busiest: int
    days: int


class HoldingChange(ContractModel):
    """Only what is given changes. It counts from the next sync on."""

    check_people: bool | None = None
    check_types: bool = True
    check_volume: bool = True
    volume_limit: int | None = Field(default=None, ge=0, le=MAX_LIMIT_OF_CHANGES)
    check_rewrites: bool = True
    add_people: list[KnownPerson] = Field(default_factory=list, max_length=1000)
    remove_people: list[str] = Field(default_factory=list, max_length=1000)
    add_types: list[str] = Field(default_factory=list, max_length=200)
    remove_types: list[str] = Field(default_factory=list, max_length=200)


_RULES = ("check_people", "check_types", "check_volume", "volume_limit", "check_rewrites")


@router.get("/held", openapi_extra=_LOOK)
def get_held(project_id: str) -> HeldOverview:
    """What waits because it is unusual, by the sync that brought it, beside a normal day."""
    as_of = _service().now()
    batches = _service().holding.batches(project_id)
    return HeldOverview(
        waiting=sum(batch.waiting for batch in batches),
        batches=[_batch(batch) for batch in batches],
        as_of=as_of,
    )


@router.get("/held/documents", openapi_extra=_READ)
def list_held_documents(
    project_id: str, page: PageQuery, sync_id: Id | None = None, decided: bool = False
) -> Page[HeldInfo]:
    """What waits, or with `decided` what people have decided, the newest first."""
    found, next_cursor = _service().holding.documents(
        project_id, sync_id=sync_id, decided=decided, cursor=page.cursor, limit=page.limit
    )
    return Page(items=[_held(one) for one in found], next_cursor=next_cursor)


@router.post(
    "/held/decisions",
    openapi_extra={
        "x-right": "build",
        "x-audit": [
            "sources.held_released",
            "sources.held_rejected",
            "sources.holding_changed",
        ],
    },
)
def decide_held(body: HoldDecision) -> GroupResult:
    """Release or reject a whole batch, or some documents of it."""
    result = _service().holding.decide(
        body.project_id,
        body.sync_id,
        body.action,
        body.reason,
        body.as_of,
        held_ids=body.held_ids,
        approve_people=body.approve_people,
        approve_types=body.approve_types,
    )
    return GroupResult(done=result.done, not_done=result.not_done, job_id=result.job_id)


@router.get("/connections/{source_id}/holding", openapi_extra=_LOOK)
def get_holding(source_id: Id) -> HoldingInfo:
    """What counts as unusual at a source."""
    service = _service()
    service.get_source(source_id)
    return _settings(service.holding.settings(source_id))


@router.patch(
    "/connections/{source_id}/holding",
    openapi_extra={"x-right": "build", "x-audit": ["sources.holding_changed"]},
)
def change_holding(source_id: Id, body: HoldingChange) -> HoldingInfo:
    """Change the limits of a source, and who is approved there."""
    service = _service()
    service.get_source(source_id)
    given = [name for name in _RULES if name in body.model_fields_set]
    service.holding.change_settings(
        source_id,
        Change(
            set_values={name: getattr(body, name) for name in given},
            add_people={person.key: person.name for person in body.add_people},
            remove_people=body.remove_people,
            add_types=body.add_types,
            remove_types=body.remove_types,
        ),
    )
    return _settings(service.holding.settings(source_id))


@router.get(
    "/documents/{document_id}/original",
    openapi_extra=_READ,
    response_class=StreamingResponse,
    responses={200: {"content": {"application/octet-stream": {}}}},
)
def get_original(document_id: Id, version: int | None = None) -> StreamingResponse:
    """The file as it came from its source, to save it. The app never opens it by itself."""
    original = _service().open_original(document_id, version=version)
    return StreamingResponse(
        original.blocks,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(original.name, safe='')}",
            "Content-Length": str(original.size_bytes),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


# Helpers


def activity_info(saved: Mapping[str, Any] | None) -> SyncActivity | None:
    return SyncActivity(**saved) if saved is not None else None


def _batch(batch: Batch) -> HeldBatch:
    return HeldBatch(
        source_id=batch.source_id,
        source_name=batch.source_name,
        sync_id=batch.sync_id,
        started_at=batch.started_at,
        waiting=batch.waiting,
        replaces=batch.replaces,
        reasons=[
            HeldReasonCount(code=code, title=TITLES[HoldCode(code)], count=count)
            for code, count in batch.reasons.most_common()
        ],
        people=[
            ActivePerson(
                name=batch.names[key] if key is not None else None,
                count=count,
                is_approved=key is not None and key not in batch.new_people,
            )
            for key, count in batch.people.most_common(_SHOWN)
        ],
        people_count=len(batch.people),
        types=[
            HeldType(label=type_label(found), count=count, is_known=found not in batch.new_types)
            for found, count in batch.types.most_common(_SHOWN)
        ],
        activity=activity_info(batch.activity),
    )


def _held(one: HeldDocument) -> HeldInfo:
    held, version = one.held, one.version
    return HeldInfo(
        id=held.id,
        document_id=held.document_id,
        source_id=held.source_id,
        sync_id=held.sync_id,
        name=version.path.rpartition("/")[2],
        path=version.path,
        url=one.document.url,
        version=held.version,
        previous_version=held.previous_version,
        media_type=version.media_type,
        type_label=type_label(version.media_type),
        size_bytes=version.size_bytes,
        modified_at=version.modified_at,
        changed_by=held.changed_by_name,
        reasons=[
            HeldReason(code=code, title=TITLES[HoldCode(code)], message=message)
            for code, message in held.reasons.items()
        ],
        share_left=held.share_left,
        has_text=version.text_digest is not None,
        state=HeldState(held.state),
        held_at=held.held_at,
        can_decide=one.can_decide,
        decided_at=held.decided_at,
        decided_by=held.decided_by,
        decision_reason=held.decision_reason,
    )


def _settings(found: Settings) -> HoldingInfo:
    rules = found.rules
    return HoldingInfo(
        check_people=rules.check_people,
        is_checking_people=rules.is_checking_people,
        people=_people(rules.people),
        other_people=_people(found.other_people),
        check_types=rules.check_types,
        types=_types(rules.types),
        other_types=_types(found.other_types),
        check_volume=rules.check_volume,
        volume_limit=rules.volume_limit,
        limit_now=found.limit,
        check_rewrites=rules.check_rewrites,
        least_left=LEAST_LEFT,
        is_first=found.is_first,
        documents=found.documents,
        usual=found.normal.usual,
        busiest=found.normal.busiest,
        days=found.normal.days,
    )


def _people(found: Mapping[str, str]) -> list[KnownPerson]:
    return [
        KnownPerson(key=key, name=name)
        for key, name in sorted(found.items(), key=lambda one: (one[1].casefold(), one[0]))
    ]


def _types(found: tuple[str, ...]) -> list[KnownType]:
    return [KnownType(media_type=one, label=type_label(one)) for one in found]
