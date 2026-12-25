"""Routes for removals: a withdrawn document or a person leaves the data and the models (MON-9)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Response
from pydantic import AwareDatetime, Field

from nx_engine.contracts.security import Actor, Security
from nx_engine.core import registry as modules
from nx_engine.core.types import ContractModel, Id
from nx_engine.modules.monitoring.names import MAX_NAMES
from nx_engine.modules.monitoring.removal_report import page_of
from nx_engine.modules.monitoring.removal_state import (
    LineChoice,
    LineDecision,
    Removal,
    RemovalSummary,
    SpellingsToConfirm,
)
from nx_engine.modules.monitoring.removals import Removals
from nx_engine.modules.monitoring.service import the_service

router = APIRouter(prefix="/removals")

MAX_DOCUMENTS = 5000
MAX_LINES = 1000
MAX_REASON = 2000
_LOOK: dict[str, Any] = {
    "x-right": "look",
    "x-no-training-content": "names of documents, datasets and versions with counts, and no text",
}
Title = Annotated[str, Field(min_length=1, max_length=200)]
Reason = Annotated[str, Field(min_length=1, max_length=MAX_REASON)]


def _who() -> Actor:
    return modules.get(Security).identity.current()


def _removals() -> Removals:
    return the_service().removals


@router.get("", openapi_extra=_LOOK)
def list_removals(project_id: Id | None = None) -> list[RemovalSummary]:
    """List the removals of a project, or of all projects, the newest first."""
    return _removals().list_all(project_id)


class DocumentRemovalRequest(ContractModel):
    project_id: Id
    document_ids: list[Id] = Field(min_length=1, max_length=MAX_DOCUMENTS)
    title: Title
    """What the user calls it, such as the number of the request."""
    request: str = Field(default="", max_length=MAX_REASON)
    with_copies: bool = True
    """Also documents of this project with exactly the same content at another place."""


@router.post(
    "/documents",
    status_code=201,
    openapi_extra={"x-right": "build", "x-audit": ["monitoring.removal_started"]},
)
def start_document_removal(body: DocumentRemovalRequest) -> Removal:
    """Search for everything that these documents touched. Nothing is deleted yet."""
    return _removals().start_documents(
        body.project_id,
        body.document_ids,
        title=body.title,
        request=body.request,
        with_copies=body.with_copies,
        actor=_who(),
    )


class PersonRemovalRequest(ContractModel):
    project_id: Id
    names: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(
        min_length=1, max_length=MAX_NAMES
    )
    """The names of one person, and other things that say who it is, such as a customer number."""
    title: Title
    request: str = Field(default="", max_length=MAX_REASON)


@router.post(
    "/person",
    status_code=201,
    openapi_extra={"x-right": "build", "x-audit": ["monitoring.removal_started"]},
)
def start_person_removal(body: PersonRemovalRequest) -> Removal:
    """Search for every way in which a person is named. Nothing is deleted yet."""
    return _removals().start_person(
        body.project_id, body.names, title=body.title, request=body.request, actor=_who()
    )


@router.get("/{removal_id}", openapi_extra=_LOOK)
def get_removal(removal_id: Id) -> Removal:
    """Return the plan of a removal, what is done, what it waits for, and its report."""
    return _removals().get(removal_id)


@router.get("/{removal_id}/spellings", openapi_extra={"x-right": "read_content"})
def list_spellings(removal_id: Id) -> SpellingsToConfirm:
    """List the ways in which the documents write the name, each with one place."""
    return _removals().spellings(removal_id)


class ConfirmSpellingsRequest(ContractModel):
    spellings: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(max_length=5000)
    document_ids: list[Id] = Field(max_length=MAX_DOCUMENTS)
    """The documents that go. The others with this name stay, and the report names them."""


@router.post(
    "/{removal_id}/confirm",
    openapi_extra={"x-right": "review", "x-audit": ["monitoring.removal_confirmed"]},
)
def confirm_spellings(removal_id: Id, body: ConfirmSpellingsRequest) -> Removal:
    """Say which spellings are this person, and which documents go. Then the app makes the plan."""
    return _removals().confirm(removal_id, body.spellings, body.document_ids, actor=_who())


@router.post(
    "/{removal_id}/search-again",
    openapi_extra={"x-right": "build", "x-audit": ["monitoring.removal_searched_again"]},
)
def search_removal_again(removal_id: Id) -> Removal:
    """Make the plan again, for example because new datasets came since."""
    return _removals().search_again(removal_id, actor=_who())


class LineDecisionRequest(ContractModel):
    choice: LineChoice
    until: AwareDatetime | None = None
    """For `keep`: the day on which somebody has to decide again."""


class LineChoiceRequest(LineDecisionRequest):
    line_id: Id


class DecideRemovalRequest(ContractModel):
    lines: list[LineChoiceRequest] = Field(max_length=MAX_LINES)
    """One for each model line with affected versions."""
    searched_at: AwareDatetime
    """From the plan that the user looked at. After another search it is refused."""
    reason: Reason


@router.post(
    "/{removal_id}/decide",
    openapi_extra={"x-right": "approve", "x-audit": ["monitoring.removal_decided"]},
)
def decide_removal(removal_id: Id, body: DecideRemovalRequest) -> Removal:
    """Begin the work. From here on the app deletes, and nobody can take that back."""
    return _removals().decide(
        removal_id,
        [LineDecision(line_id=it.line_id, choice=it.choice, until=it.until) for it in body.lines],
        seen=body.searched_at,
        reason=body.reason,
        actor=_who(),
    )


class ChooseAgainRequest(LineDecisionRequest):
    reason: Reason


@router.post(
    "/{removal_id}/lines/{line_id}",
    openapi_extra={"x-right": "approve", "x-audit": ["monitoring.removal_line_decided"]},
)
def choose_again_for_line(removal_id: Id, line_id: Id, body: ChooseAgainRequest) -> Removal:
    """Choose another way for one model line while the work waits for it."""
    decision = LineDecision(line_id=line_id, choice=body.choice, until=body.until)
    return _removals().choose_again(removal_id, decision, reason=body.reason, actor=_who())


class AcceptRiskRequest(ContractModel):
    until: AwareDatetime
    reason: Reason


@router.post(
    "/{removal_id}/accept-risk",
    openapi_extra={"x-right": "approve", "x-audit": ["monitoring.removal_risk_accepted"]},
)
def accept_removal_risk(removal_id: Id, body: AcceptRiskRequest) -> Removal:
    """Keep everything until a day, with a name and a reason. Then somebody decides again."""
    return _removals().accept_risk(removal_id, until=body.until, reason=body.reason, actor=_who())


@router.post(
    "/{removal_id}/try-again",
    openapi_extra={"x-right": "build", "x-audit": ["monitoring.removal_tried_again"]},
)
def try_removal_again(removal_id: Id) -> Removal:
    """Go on now, and try once more what did not work out."""
    return _removals().try_again(removal_id, actor=_who())


class EndRemovalRequest(ContractModel):
    reason: Reason


@router.post(
    "/{removal_id}/end-with-rest",
    openapi_extra={"x-right": "approve", "x-audit": ["monitoring.removal_ended"]},
)
def end_removal_with_rest(removal_id: Id, body: EndRemovalRequest) -> Removal:
    """End it although the app could not delete everything. The report says what is left."""
    return _removals().end_with_rest(removal_id, reason=body.reason, actor=_who())


class CancelRemovalRequest(ContractModel):
    reason: str = Field(default="", max_length=MAX_REASON)


@router.post(
    "/{removal_id}/cancel",
    openapi_extra={"x-right": "build", "x-audit": ["monitoring.removal_cancelled"]},
)
def cancel_removal(removal_id: Id, body: CancelRemovalRequest) -> Removal:
    """Stop before anything was deleted. The names that were typed are forgotten."""
    return _removals().cancel(removal_id, reason=body.reason, actor=_who())


@router.get(
    "/{removal_id}/report",
    response_class=Response,
    responses={200: {"content": {"text/html": {"schema": {"type": "string"}}}}},
    openapi_extra=_LOOK,
)
def get_removal_report(removal_id: Id) -> Response:
    """Return the report as one HTML page that opens without the app."""
    removal = _removals().get(removal_id)
    return Response(page_of(removal), media_type="text/html; charset=utf-8")
