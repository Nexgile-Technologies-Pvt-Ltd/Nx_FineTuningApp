"""Routes of time limits, legal holds and deletion. All of them need an admin of the whole server."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from typing import Annotated, Self

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from pydantic import Field

from nx_engine.contracts.security import DataKind
from nx_engine.core.types import ContractModel, Id, UtcDatetime
from nx_engine.modules.security.audit.routes import leaves
from nx_engine.modules.security.identity.routes import ADMINS, ONE_LINE
from nx_engine.modules.security.retention.holds import Hold
from nx_engine.modules.security.retention.limits import MIN_DAYS, Limit
from nx_engine.modules.security.retention.questions import About, Choice, Question
from nx_engine.modules.security.retention.service import (
    Coming,
    ComingGroup,
    DeletedItem,
    Deletion,
    RetentionService,
)

router = APIRouter(prefix="/retention")

Why = Annotated[str, Field(min_length=3, max_length=300, pattern=ONE_LINE)]


def _service() -> RetentionService:
    from nx_engine.modules.security.service import for_workspace

    return for_workspace().retention


Service = Annotated[RetentionService, Depends(_service)]


class TimeLimitView(ContractModel):
    id: Id
    kind: DataKind
    project_id: Id | None
    """None: for every project."""
    days: int
    is_law: bool
    """A law demands that the data is gone after this time."""
    why: str
    made_by: str
    from_at: UtcDatetime
    until_at: UtcDatetime | None

    @classmethod
    def of(cls, it: Limit) -> Self:
        return cls(**{name: getattr(it, name) for name in cls.model_fields})


class DataKindView(ContractModel):
    kind: DataKind
    can_end: bool
    """False: no part of the app can delete this by a time limit yet."""
    least_days: int


class DeletionQuestionView(ContractModel):
    id: Id
    about: About
    kind: DataKind
    project_id: Id | None
    object_name: str
    reason: str
    is_open: bool
    choice: Choice | None
    why: str | None
    decided_by: str | None
    decided_at: UtcDatetime | None

    @classmethod
    def of(cls, it: Question, *, is_open: bool) -> Self:
        names = [name for name in cls.model_fields if name != "is_open"]
        return cls(is_open=is_open, **{name: getattr(it, name) for name in names})


class RetentionView(ContractModel):
    limits: list[TimeLimitView]
    kinds: list[DataKindView]
    questions: list[DeletionQuestionView]
    next_round_at: UtcDatetime


@router.get("", openapi_extra=ADMINS)
def get_retention(service: Service) -> RetentionView:
    """The time limits, and what a person has to decide."""
    now = service.now()
    return RetentionView(
        limits=[TimeLimitView.of(it) for it in service.limits.all()],
        kinds=[
            DataKindView(
                kind=kind, can_end=bool(service.keepers(kind)), least_days=MIN_DAYS.get(kind, 1)
            )
            for kind in DataKind
        ],
        questions=[
            DeletionQuestionView.of(it, is_open=it.is_open(now)) for it in service.questions.all()
        ],
        next_round_at=service.next_round(),
    )


class TimeLimitDraft(ContractModel):
    kind: DataKind
    project_id: Id | None = None
    days: Annotated[int, Field(ge=1, le=36_500)]
    is_law: bool = False
    why: Why


@router.put("/limits", openapi_extra=leaves("security.time_limit_changed") | ADMINS)
def set_time_limit(service: Service, body: TimeLimitDraft) -> TimeLimitView:
    """Replaces the limit for the same data. One that deletes earlier begins to count after a week."""
    limit = service.set_limit(
        body.kind, body.project_id, body.days, is_law=body.is_law, why=body.why.strip()
    )
    return TimeLimitView.of(limit)


@router.delete(
    "/limits/{limit_id}",
    status_code=204,
    openapi_extra=leaves("security.time_limit_removed") | ADMINS,
)
def remove_time_limit(service: Service, limit_id: Id) -> None:
    """It counts for another week."""
    service.limits.remove(limit_id)


# -- what comes ------------------------------------------------------------------------------------------ #


class ComingItemView(ContractModel):
    id: str
    name: str
    since: UtcDatetime
    on: UtcDatetime
    is_held: bool
    question_id: Id | None
    """Somebody has to decide about it, or decided to keep it."""

    @classmethod
    def of(cls, it: Coming) -> Self:
        return cls(
            id=it.item.id, name=it.item.name, since=it.item.since, on=it.on, is_held=it.is_held,
            question_id=it.question.id if it.question else None,
        )  # fmt: skip


class ComingGroupView(ContractModel):
    kind: DataKind
    project_id: Id | None
    project_name: str | None
    rule: str
    items: list[ComingItemView]
    there_are_more: bool

    @classmethod
    def of(cls, it: ComingGroup) -> Self:
        return cls(
            kind=it.plan.kind, project_id=it.plan.project_id, project_name=it.project_name,
            rule=(it.plan.law or it.plan.limit).in_words(),
            items=[ComingItemView.of(one) for one in it.items], there_are_more=it.there_are_more,
        )  # fmt: skip


@router.get("/coming", openapi_extra=ADMINS)
def list_coming_deletions(
    service: Service, days: Annotated[int, Query(ge=1, le=366)] = 30
) -> list[ComingGroupView]:
    """What goes in the next days, and what stays because of a hold or a decision."""
    return [ComingGroupView.of(it) for it in service.coming(timedelta(days=days))]


class DeletionDecision(ContractModel):
    choice: Choice
    why: Why


@router.post("/questions/{question_id}", openapi_extra=leaves("security.deletion_decided") | ADMINS)
def decide_about_deletion(
    service: Service, question_id: Id, body: DeletionDecision
) -> DeletionQuestionView:
    """`delete` counts from the next round on."""
    found = service.questions.decide(question_id, body.choice, body.why.strip())
    return DeletionQuestionView.of(found, is_open=False)


# -- legal holds ------------------------------------------------------------------------------------------ #


class LegalHoldView(ContractModel):
    id: Id
    kind: str
    """`project`, `document` or `person`."""
    object_name: str
    why: str
    made_at: UtcDatetime
    made_by: str
    ended_at: UtcDatetime | None
    ended_by: str | None
    ended_why: str | None
    protects_until: UtcDatetime | None
    """None: until somebody ends it."""

    @classmethod
    def of(cls, it: Hold) -> Self:
        return cls(**{name: getattr(it, name) for name in cls.model_fields})


@router.get("/holds", openapi_extra=ADMINS)
def list_legal_holds(service: Service) -> list[LegalHoldView]:
    """Those that protect something today come first."""
    return [LegalHoldView.of(it) for it in service.holds.all()]


class LegalHoldDraft(ContractModel):
    kind: Annotated[str, Field(pattern="^(project|document|person)$")]
    object_id: Id
    why: Why


@router.post("/holds", status_code=201, openapi_extra=leaves("security.hold_added") | ADMINS)
def add_legal_hold(service: Service, body: LegalHoldDraft) -> LegalHoldView:
    """From now on, nobody can delete what it protects."""
    return LegalHoldView.of(service.holds.add(body.kind, body.object_id, body.why.strip()))


class LegalHoldEnd(ContractModel):
    why: Why


@router.post("/holds/{hold_id}/end", openapi_extra=leaves("security.hold_ended") | ADMINS)
def end_legal_hold(service: Service, hold_id: Id, body: LegalHoldEnd) -> LegalHoldView:
    """It still protects for a week."""
    return LegalHoldView.of(service.holds.end(hold_id, body.why.strip()))


class HoldableDocument(ContractModel):
    id: Id
    path: str


@router.get("/documents", openapi_extra=ADMINS)
def find_documents_for_hold(
    service: Service, project_id: Id, text: Annotated[str, Query(max_length=200)] = ""
) -> list[HoldableDocument]:
    """The first 20 documents with this text in their name. Never their content."""
    found = service.holds.documents(project_id, text.strip())
    return [HoldableDocument(id=it, path=path) for it, path in found]


# -- certificates ------------------------------------------------------------------------------------------ #


class DeletionView(ContractModel):
    id: Id
    started_at: UtcDatetime
    finished_at: UtcDatetime | None
    """None: it still runs, or goes on after the next start."""
    items: int
    failed: int
    with_rest: int
    """Items of which something is left elsewhere in the app."""
    backups: str | None
    backups_until: UtcDatetime | None
    """When the last backup with this data goes. None: nobody knows, and `backups` says why."""
    digest: str | None
    """SHA-256 of the file. The activity log has it too."""

    @classmethod
    def of(cls, it: Deletion) -> Self:
        return cls(
            id=it.id, started_at=it.started_at, finished_at=it.finished_at, items=it.items,
            failed=it.failed, with_rest=it.with_rest,
            backups=it.backups.says if it.backups else None,
            backups_until=it.backups.until if it.backups else None, digest=it.digest,
        )  # fmt: skip


class DeletedItemView(ContractModel):
    position: int
    kind: DataKind
    id: str
    name: str
    rule: str
    decided: str | None
    state: str
    """`deleting`, `deleted` or `failed`."""
    at: UtcDatetime
    left: list[str]
    problem: str | None

    @classmethod
    def of(cls, it: DeletedItem) -> Self:
        return cls(**{name: getattr(it, name) for name in cls.model_fields})


@router.get("/deletions", openapi_extra=ADMINS)
def list_deletions(
    service: Service,
    before: Id | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[DeletionView]:
    """The newest first. For more, give the ID of the last one."""
    return [DeletionView.of(it) for it in service.deletions(before=before, limit=limit)]


@router.get("/deletions/{deletion_id}", openapi_extra=ADMINS)
def list_deleted_items(
    service: Service,
    deletion_id: Id,
    after: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> list[DeletedItemView]:
    """What one certificate lists, in order."""
    service.deletion(deletion_id)
    return [DeletedItemView.of(it) for it in service.items(deletion_id, after=after, limit=limit)]


@router.get(
    "/deletions/{deletion_id}/certificate",
    response_class=StreamingResponse,
    openapi_extra=ADMINS,
)
def get_deletion_certificate(service: Service, deletion_id: Id) -> StreamingResponse:
    """The certificate as a file, one line of JSON for the round and one for each item."""
    return StreamingResponse(
        service.certificate(deletion_id),
        media_type="application/x-ndjson",
        headers={"content-disposition": f'attachment; filename="deletion-{deletion_id}.jsonl"'},
    )


__all__: Sequence[str] = ["router"]
