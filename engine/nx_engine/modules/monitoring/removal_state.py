"""What a removal is and what the screens show of it (MON-9). `removals.py` says what happens."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import TypeAdapter
from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.monitoring import TOPIC_REMOVAL
from nx_engine.contracts.security import Actor
from nx_engine.core.errors import ConflictError, InvalidError, NotFoundError
from nx_engine.modules.monitoring.models import RemovalItemRow, RemovalRow
from nx_engine.modules.monitoring.names import Spelling, pattern
from nx_engine.modules.monitoring.ports import Publish
from nx_engine.modules.monitoring.removal_data import RemovalNote, Subject, TouchedItem

ACTOR = TypeAdapter(Actor)
ITEM = TypeAdapter(TouchedItem)
NOTE = TypeAdapter(RemovalNote)
SPELLING = TypeAdapter(Spelling)
APP_ERROR = "The app had an error. The log has more."
BY_ITSELF = "Nothing to do. It goes on by itself."


class RemovalKind(StrEnum):
    DOCUMENTS = "documents"
    PERSON = "person"


class RemovalState(StrEnum):
    SEARCHING = "searching"
    TO_CONFIRM = "to_confirm"
    """Somebody has to say which spellings are this person."""
    TO_DECIDE = "to_decide"
    """The plan is there, and somebody decides about it."""
    WORKING = "working"
    ACCEPTED = "accepted"
    """Somebody accepted the risk, for everything or for some model lines, until a date."""
    DONE = "done"
    CANCELLED = "cancelled"


class LineChoice(StrEnum):
    """What happens to the affected versions of a model line."""

    REPLACE = "replace"
    """Train a new version without the data, and delete the old ones once it is live."""
    TAKE_OUT = "take_out"
    """Delete them now. Nothing answers in their place until somebody releases a new version."""
    KEEP = "keep"
    """Accept the risk until a date."""


class RemovalOutcome(StrEnum):
    OPEN = "open"
    DELETED = "deleted"
    CHANGED = "changed"
    """The cases went out of the test set."""
    KEPT = "kept"
    """Somebody accepted the risk."""
    GONE = "gone"
    """It was deleted before."""
    LEFT = "left"
    """It should be gone, and it is not. `left` and `detail` say why."""
    NOTED = "noted"
    """An export. Nobody can delete it from here."""


OUT = (RemovalOutcome.DELETED, RemovalOutcome.CHANGED, RemovalOutcome.GONE)
"""A search must not find these any more."""


class RemovalNotFoundError(NotFoundError):
    code = "monitoring.removal_not_found"

    def __init__(self) -> None:
        super().__init__("There is no removal with this ID.", next_step="Load the list again.")


class RemovalStateError(ConflictError):
    code = "monitoring.removal_state"


class RemovalNotValidError(InvalidError):
    code = "monitoring.removal_not_valid"


# What the screens show


@dataclass(frozen=True, slots=True, kw_only=True)
class SuggestedSpelling:
    spelling: Spelling
    is_likely: bool
    """False when it could be somebody else, such as a family name alone."""


@dataclass(frozen=True, slots=True, kw_only=True)
class NamedDocument:
    id: str
    name: str
    folder: str


@dataclass(frozen=True, slots=True, kw_only=True)
class SpellingsToConfirm:
    suggested: tuple[SuggestedSpelling, ...]
    documents: tuple[NamedDocument, ...]
    """Documents with one of the suggested spellings in them."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RemovalItem:
    item: TouchedItem
    outcome: RemovalOutcome
    detail: str | None
    left: tuple[str, ...]
    certificate_id: str | None
    at: datetime | None


@dataclass(frozen=True, slots=True, kw_only=True)
class RemovalLine:
    """A model line with affected versions that are still there."""

    line_id: str
    line_name: str
    versions: int
    in_service: tuple[str, ...]
    """What answers users now, or would after a step back."""
    can_replace: bool
    """There is a live version that a refresh can train again without the data."""
    choice: LineChoice | None
    until: datetime | None
    refresh_id: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class RemovalSummary:
    id: str
    project_id: str
    kind: RemovalKind
    title: str
    state: RemovalState
    asked_by: str
    asked_at: datetime
    waits_for: str | None
    next_step: str | None
    risk_until: datetime | None
    ended_at: datetime | None


@dataclass(frozen=True, slots=True, kw_only=True)
class RemovalStay:
    """One thing that stays after the removal."""

    what: str
    why: str
    until: datetime | None = None
    """None: nobody knows the day, or it stays for good. `why` says which."""
    since: datetime | None = None
    """When an export left the app."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RemovalReport:
    searched_at: datetime
    """The last search was at this time."""
    is_clean: bool
    """The search found nothing in the active data, apart from what somebody decided to keep."""
    deleted: int
    stays: tuple[RemovalStay, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class Removal:
    about: RemovalSummary
    request: str
    items: tuple[RemovalItem, ...]
    lines: tuple[RemovalLine, ...]
    notes: tuple[RemovalNote, ...]
    searched_at: datetime | None
    decided_by: str | None
    decided_at: datetime | None
    decision_reason: str | None
    screen_path: str | None
    can_cancel: bool
    has_rest: bool
    """Something is still there that should be gone. Somebody can end the removal all the same."""
    end_reason: str | None
    report: RemovalReport | None


@dataclass(frozen=True, slots=True, kw_only=True)
class LineDecision:
    line_id: str
    choice: LineChoice
    until: datetime | None = None


# The rows behind it


def load(session: Session, removal_id: str) -> RemovalRow:
    row = session.get(RemovalRow, removal_id)
    if row is None:
        raise RemovalNotFoundError
    return row


def items_of(session: Session, removal_id: str) -> Sequence[RemovalItemRow]:
    return session.scalars(
        select(RemovalItemRow)
        .where(RemovalItemRow.removal_id == removal_id)
        .order_by(RemovalItemRow.place)
    ).all()


def subject_of(row: RemovalRow) -> Subject:
    return Subject(
        project_id=row.project_id,
        document_ids=tuple(row.document_ids),
        spellings=tuple(row.spellings),
    )


def go_on(row: RemovalRow) -> None:
    """Nothing holds it up any more, as far as anybody knows."""
    row.waits_for = row.next_step = row.screen_path = row.next_at = None


def can_cancel(row: RemovalRow) -> bool:
    return row.began_at is None and row.state in (
        RemovalState.SEARCHING,
        RemovalState.TO_CONFIRM,
        RemovalState.TO_DECIDE,
    )


def has_rest(items: Iterable[RemovalItemRow]) -> bool:
    return any(it.outcome == RemovalOutcome.LEFT for it in items)


def shown(row: RemovalRow, it: RemovalItemRow) -> str:
    """The name of a file can have the name of the person in it. Not where it is kept for longer
    than the removal, such as in an alert or a certificate."""
    return without_name(row.spellings, str(it.found["name"]))


def quoted(name: str) -> str:
    """The name of a dataset version has its quotes already."""
    return name if name.startswith("“") else f"“{name}”"


def without_name(spellings: Collection[str], text: str) -> str:
    if not spellings:
        return text
    plain = text.replace("_", " ")
    cleaned = pattern(spellings).sub("…", plain)
    return text if cleaned == plain else cleaned


def forget_names(session: Session, row: RemovalRow) -> None:
    """Otherwise the record of the removal would be the last place with the name."""
    for it in items_of(session, row.id):
        it.found = {**it.found, "name": shown(row, it)}
    row.kept_documents = [
        {**it, "name": without_name(row.spellings, it["name"])} for it in row.kept_documents
    ]
    row.names, row.spellings, row.suggested = [], [], []


def name_of(actor: Mapping[str, Any] | None) -> str | None:
    return None if actor is None else str(actor["name"])


def to_summary(row: RemovalRow) -> RemovalSummary:
    return RemovalSummary(
        id=row.id,
        project_id=row.project_id,
        kind=RemovalKind(row.kind),
        title=row.title,
        state=RemovalState(row.state),
        asked_by=str(row.asked_by["name"]),
        asked_at=row.asked_at,
        waits_for=row.waits_for,
        next_step=row.next_step,
        risk_until=row.risk_until,
        ended_at=row.ended_at,
    )


def to_item(row: RemovalItemRow) -> RemovalItem:
    return RemovalItem(
        item=ITEM.validate_python(row.found),
        outcome=RemovalOutcome(row.outcome),
        detail=row.detail,
        left=tuple(row.left),
        certificate_id=row.certificate_id,
        at=row.at,
    )


def tell(publish: Publish, row: RemovalRow) -> None:
    publish(
        TOPIC_REMOVAL,
        {"project_id": row.project_id, "removal_id": row.id, "state": str(row.state)},
    )
