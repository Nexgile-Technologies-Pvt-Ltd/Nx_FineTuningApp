"""Routes for newer lists of models, and for what they change."""

from __future__ import annotations

import base64
import binascii
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Path
from pydantic import Field

from nx_engine.contracts.catalogue import DecisionCode, Purpose
from nx_engine.core.types import ContractModel, UtcDatetime
from nx_engine.modules.catalogue.answers import LicenceOut, licence_out, the_service
from nx_engine.modules.catalogue.updates.records import (
    Change,
    Item,
    ItemKind,
    ItemState,
    ListSource,
    TakenList,
    UpdateAddress,
)
from nx_engine.modules.catalogue.updates.signed import MAX_BYTES, UpdateError
from nx_engine.modules.catalogue.updates.terms import ChangeKind, Terms, TermsDirection
from nx_engine.modules.catalogue.updates.watch import Taken

router = APIRouter()

type ItemId = Annotated[str, Path(max_length=100)]


class TakenListOut(ContractModel):
    released_on: date
    edition: int
    source: ListSource
    taken_at: UtcDatetime
    taken_by: str


class AddressOut(ContractModel):
    url: str
    looked_at: UtcDatetime | None
    problem: str | None = Field(description="Why the last look brought nothing.")


class TermsOut(ContractModel):
    """One side of a change."""

    licences: list[LicenceOut]
    retires_on: date | None
    source_url: str | None = Field(description="Where the date of the retirement was read.")


class ChangeItemOut(ContractModel):
    """A model line, a dataset or a route that the change is about."""

    id: str
    kind: ItemKind
    subject_id: str
    subject_name: str
    line_id: str | None
    project_id: str | None
    model_id: str
    model_name: str
    purpose: Purpose
    terms_version: str | None = Field(
        description="For a dataset: the version of the terms that its rows keep."
    )
    before: DecisionCode | None
    after: DecisionCode | None = Field(description="What the gate says about a new use.")
    last_used_at: UtcDatetime | None
    state: ItemState
    decided_by: str | None
    decided_at: UtcDatetime | None
    reason: str | None
    replacement_name: str | None


class ModelChangeOut(ContractModel):
    id: str
    kind: ChangeKind
    model_names: list[str]
    before: TermsOut
    after: TermsOut
    direction: TermsDirection
    is_warning: bool = Field(description="False for a note: nothing became worse.")
    takes_back: str | None = Field(description="The ID of the earlier change that it takes back.")
    found_at: UtcDatetime
    items: list[ChangeItemOut]


class SoonOut(ContractModel):
    model_id: str
    model_name: str
    retires_on: date
    source_url: str | None
    line_names: list[str]


class UpdatesOut(ContractModel):
    """The list in use, and everything that newer lists changed."""

    in_use: TakenListOut
    is_old: bool = Field(description="True when the list is more than 90 days old.")
    lists: list[TakenListOut] = Field(description="Every list that was in use, the newest first.")
    address: AddressOut | None
    open_count: int = Field(description="How many tasks wait for a decision.")
    soon: list[SoonOut] = Field(description="Models that are switched off within 90 days.")
    changes: list[ModelChangeOut]


class ListIn(ContractModel):
    content_base64: str = Field(max_length=MAX_BYTES * 4 // 3 + 4)


class AddressIn(ContractModel):
    url: str = Field(max_length=500)
    internal: bool = Field(default=False, description="It may be a computer inside the network.")


class TakenOut(ContractModel):
    is_new: bool = Field(description="False when the app already used this list.")
    released_on: date
    change_count: int
    warning_count: int
    unknown_models: list[str] = Field(
        description="Models that only a newer version of the app brings."
    )


class ReplaceIn(ContractModel):
    replacement_id: str | None = Field(default=None, max_length=300)
    reason: str = Field(default="", max_length=300)


class AcceptIn(ContractModel):
    reason: str = Field(max_length=300)
    decided_by: str = Field(
        default="",
        max_length=200,
        description="Who judged it, for example the counsel. A dataset needs it.",
    )


# --- the list ----------------------------------------------------------------


@router.get(
    "/updates",
    openapi_extra={
        "x-right": "look",
        "x-no-training-content": "The only text is the condition of a licence.",
    },
)
def get_updates() -> UpdatesOut:
    """Return the list in use, its age, and each change with what it is about."""
    updates = the_service().updates
    found = updates.changes()
    address = updates.address()
    return UpdatesOut(
        in_use=_list(updates.list_in_use),
        is_old=updates.is_old(),
        lists=[_list(one) for one in updates.lists()],
        address=_address(address) if address else None,
        open_count=sum(item.state is ItemState.OPEN for _, items in found for item in items),
        soon=[
            SoonOut(
                model_id=one.model.id,
                model_name=one.model.name,
                retires_on=one.on,
                source_url=one.model.retires_on.source_url,
                line_names=list(one.line_names),
            )
            for one in updates.switched_off_soon()
        ],
        changes=[_change(change, items) for change, items in found],
    )


@router.post(
    "/updates",
    openapi_extra={"x-right": "manage everywhere", "x-audit": ["catalogue.list_taken"]},
)
def take_list(body: ListIn) -> TakenOut:
    """Use a newer list from a file. The app checks its signature first."""
    try:
        content = base64.b64decode(body.content_base64, validate=True)
    except (binascii.Error, ValueError):
        raise UpdateError("The file did not arrive in one piece.") from None
    return _taken(the_service().updates.take(content))


@router.post(
    "/updates/look",
    openapi_extra={"x-right": "manage everywhere", "x-audit": ["catalogue.list_taken"]},
)
def look_for_list() -> TakenOut:
    """Ask the saved address for a newer list now."""
    return _taken(the_service().updates.look())


@router.put(
    "/updates/address",
    openapi_extra={"x-right": "manage everywhere", "x-audit": ["catalogue.update_address_set"]},
)
def set_update_address(body: AddressIn) -> AddressOut:
    """Save where newer lists are, and allow the connection to it. The app looks once a day."""
    return _address(the_service().updates.set_address(body.url, internal=body.internal))


@router.delete(
    "/updates/address",
    status_code=204,
    openapi_extra={
        "x-right": "manage everywhere",
        "x-audit": ["catalogue.update_address_removed"],
    },
)
def remove_update_address() -> None:
    """Never look by itself again, and take back the permission."""
    the_service().updates.remove_address()


# --- decisions ---------------------------------------------------------------


@router.post(
    "/updates/items/{item_id}/check",
    openapi_extra={"x-right": "build", "x-audit": ["catalogue.change_decided"]},
)
def check_change_again(item_id: ItemId) -> ChangeItemOut:
    """Ask the licence gate again with the terms of today. The task closes when it says yes."""
    return _item(the_service().updates.check_again(item_id))


@router.post(
    "/updates/items/{item_id}/replace",
    openapi_extra={"x-right": "build", "x-audit": ["catalogue.change_decided"]},
)
def replace_changed_model(item_id: ItemId, body: ReplaceIn) -> ChangeItemOut:
    """Note that another model takes over. The app changes no line and no route by itself."""
    service = the_service()
    replacement = service.get_model(body.replacement_id) if body.replacement_id else None
    return _item(service.updates.replace_model(item_id, replacement, body.reason))


@router.post(
    "/updates/items/{item_id}/accept",
    openapi_extra={"x-right": "build", "x-audit": ["catalogue.change_decided"]},
)
def accept_change(item_id: ItemId, body: AcceptIn) -> ChangeItemOut:
    """Go on as before, with a reason."""
    return _item(the_service().updates.accept(item_id, body.reason, body.decided_by))


# --- turning records into answers --------------------------------------------


def _taken(taken: Taken) -> TakenOut:
    return TakenOut(
        is_new=taken.is_new,
        released_on=taken.list.released_on,
        change_count=len(taken.changes),
        warning_count=sum(change.is_warning for change in taken.changes),
        unknown_models=list(taken.unknown_models),
    )


def _list(one: TakenList) -> TakenListOut:
    return TakenListOut(
        released_on=one.released_on,
        edition=one.edition,
        source=one.source,
        taken_at=one.taken_at,
        taken_by=one.taken_by,
    )


def _address(address: UpdateAddress) -> AddressOut:
    return AddressOut(url=address.url, looked_at=address.looked_at, problem=address.problem)


def _change(change: Change, items: list[Item]) -> ModelChangeOut:
    return ModelChangeOut(
        id=change.id,
        kind=change.kind,
        model_names=[_name(one) for one in change.model_ids],
        before=_terms(change.before),
        after=_terms(change.after),
        direction=change.direction,
        is_warning=change.is_warning,
        takes_back=change.takes_back,
        found_at=change.found_at,
        items=[_item(one) for one in items],
    )


def _terms(terms: Terms) -> TermsOut:
    return TermsOut(
        licences=[licence_out(one) for one in terms.licences],
        retires_on=terms.retires_on.value,
        source_url=terms.retires_on.source_url,
    )


def _item(item: Item) -> ChangeItemOut:
    about = item.affected
    return ChangeItemOut(
        id=item.id,
        kind=about.kind,
        subject_id=about.subject_id,
        subject_name=about.subject_name,
        line_id=about.line_id,
        project_id=about.project_id,
        model_id=about.model_id,
        model_name=_name(about.model_id),
        purpose=about.purpose,
        terms_version=about.terms_version,
        before=about.before,
        after=about.after,
        last_used_at=about.last_used_at,
        state=item.state,
        decided_by=item.decided_by,
        decided_at=item.decided_at,
        reason=item.reason,
        replacement_name=_name(item.replacement_id) if item.replacement_id else None,
    )


def _name(model_id: str) -> str:
    entry = the_service().find(model_id)
    return entry.name if entry else model_id
