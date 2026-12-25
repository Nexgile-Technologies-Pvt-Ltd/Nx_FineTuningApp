"""What the app keeps about newer lists: each list, each change, and what each change affects."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum

from nx_engine.contracts.catalogue import DecisionCode, Purpose
from nx_engine.modules.catalogue.updates.terms import ChangeKind, Terms, TermsDirection


class ListSource(StrEnum):
    APP = "app"
    """It came with this version of the app."""

    FILE = "file"
    ADDRESS = "address"


class ItemKind(StrEnum):
    LINE = "line"
    DATASET = "dataset"
    ROUTE = "route"


class ItemState(StrEnum):
    NOTED = "noted"
    """The change made nothing worse, so nobody has to do anything."""

    OPEN = "open"
    CHECKED = "checked"
    """Somebody asked the gate again, and today's terms allow this use."""

    REPLACE = "replace"
    """Somebody decided to use another model. The app itself changes nothing."""

    ACCEPTED = "accepted"
    """Somebody accepted it with a reason."""

    TAKEN_BACK = "taken_back"
    """A later list took the change back."""

    NEWER_CHANGE = "newer_change"
    """The same thing changed once more, and that change has a task of its own."""


OPEN_STATES = frozenset({ItemState.OPEN, ItemState.REPLACE})


@dataclass(frozen=True, slots=True, kw_only=True)
class TakenList:
    id: str
    released_on: date
    edition: int
    source: ListSource
    key_id: str | None
    taken_at: datetime
    taken_by: str

    @property
    def order(self) -> tuple[date, int]:
        return (self.released_on, self.edition)


@dataclass(frozen=True, slots=True, kw_only=True)
class Affected:
    """Something of ours that a change is about."""

    kind: ItemKind
    subject_id: str
    subject_name: str
    line_id: str | None
    project_id: str | None
    model_id: str
    """The model in the catalogue whose terms or date changed."""

    purpose: Purpose
    terms_version: str | None = None
    """For a dataset: the version of the terms that its rows keep."""

    before: DecisionCode | None = None
    after: DecisionCode | None = None
    """What the gate says about a new use. None when the change is not about terms."""

    last_used_at: datetime | None = None

    @property
    def gets_blocked(self) -> bool:
        return self.before is DecisionCode.ALLOWED and self.after is not DecisionCode.ALLOWED


@dataclass(frozen=True, slots=True, kw_only=True)
class Item:
    """One affected thing with what somebody decided about it."""

    id: str
    change_id: str
    affected: Affected
    state: ItemState
    decided_by: str | None = None
    decided_at: datetime | None = None
    reason: str | None = None
    replacement_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Change:
    id: str
    list_id: str
    kind: ChangeKind
    model_ids: tuple[str, ...]
    before: Terms
    after: Terms
    direction: TermsDirection
    is_warning: bool
    """False for a note: the change made nothing worse."""

    takes_back: str | None
    """The earlier change that this one takes back."""

    found_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class UpdateAddress:
    """Where the app looks for a newer list by itself, and how that went the last time."""

    url: str
    looked_at: datetime | None = None
    problem: str | None = None
