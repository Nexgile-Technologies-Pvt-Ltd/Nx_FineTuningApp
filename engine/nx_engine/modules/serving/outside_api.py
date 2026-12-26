"""Routes for copies of released versions at other places (SRV-9). `api.py` includes them."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import EgressPurpose
from nx_engine.contracts.serving import PlaceKind
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, UtcDatetime
from nx_engine.modules.serving.line_api import version_names
from nx_engine.modules.serving.models import OutsideRow
from nx_engine.modules.serving.outside import job as outside_job
from nx_engine.modules.serving.outside.base import Finding
from nx_engine.modules.serving.outside.places import Address, Place, addresses
from nx_engine.modules.serving.outside.rights import documents
from nx_engine.modules.serving.outside.service import OutsideState, What
from nx_engine.modules.serving.outside.settings import PlaceSettings
from nx_engine.modules.serving.service import service

router = APIRouter()

ONLY_LOOKS = "Changes nothing: it only asks."


class PlaceAddress(ContractModel):
    """A computer that the app connects to for a place."""

    host: str
    port: int
    for_questions: bool = Field(description="Questions of users go there. Otherwise files.")

    @classmethod
    def of(cls, address: Address) -> PlaceAddress:
        return cls(
            host=address.host,
            port=address.port,
            for_questions=address.purpose is EgressPurpose.MODEL_CALL,
        )


class OutsidePlace(ContractModel):
    """An account at a place where versions can run too."""

    id: Id
    name: str
    kind: PlaceKind
    region: str
    gpu: str = Field(description="What the price book has a price for.")
    copies: int = Field(description="So many are there now.")


class OutsidePlaceList(ContractModel):
    items: list[OutsidePlace]


class PlaceDetail(OutsidePlace):
    settings: PlaceSettings
    addresses: list[PlaceAddress]


class PlaceWanted(ContractModel):
    name: str = Field(min_length=1, max_length=100)
    settings: PlaceSettings
    secret: str | None = Field(
        None,
        max_length=20_000,
        description="The secret access key, or the token of the cluster. It goes to the secret "
        "store of this computer. Empty: the one from before stays.",
    )


class PlaceDocument(ContractModel):
    title: str
    text: str


class PlaceNeeds(ContractModel):
    """What a place needs before the app can send something there."""

    addresses: list[PlaceAddress] = Field(description="Saving the place allows them.")
    documents: list[PlaceDocument] = Field(
        description="The permissions that the app needs there, for its administrator to copy."
    )


class PlaceTry(ContractModel):
    missing_rights: list[str] = Field(description="Empty: nothing is missing, as far as we see.")


class CopyFile(ContractModel):
    name: str
    sha256: str
    size: int


class VersionOutside(ContractModel):
    """A copy of a released version at another place."""

    id: Id
    line_id: Id
    line_name: str
    project_id: Id
    version_id: str
    version_name: str
    place_id: Id
    place_kind: PlaceKind
    place_name: str
    region: str
    name: str = Field(description="What it is called there.")
    state: OutsideState
    answers: bool = Field(description="Questions can go there now.")
    closed_because: str | None = Field(
        None, description="Why a copy that is ready does not answer."
    )
    digest: str | None = Field(
        None, description="The SHA-256 of the list of all files with their digests."
    )
    files: list[CopyFile]
    things: list[str] = Field(description="What else is there now, with its name.")
    cost_is_known: bool
    sent_at: UtcDatetime
    ready_at: UtcDatetime | None = None
    checked_at: UtcDatetime | None = None
    differences: list[str] = Field(description="What the last check has found.")
    removed_at: UtcDatetime | None = None
    left: list[str] = Field(description="What could not be removed there.")
    reason: str | None = None
    next_step: str | None = None
    job_id: str | None = Field(None, description="The job that works on it now.")


class VersionOutsideList(ContractModel):
    items: list[VersionOutside] = Field(description="The newest first.")


class PlaceFinding(ContractModel):
    """One thing that speaks against sending a version to a place."""

    problem: str
    next_step: str
    link: str | None = Field(None, description="The rule in the documentation of the place.")
    stops: bool = Field(description="False: a person has to know it, and can go on.")


class SendForecast(ContractModel):
    """What sending a version to a place would mean. Nothing was sent for it."""

    version_name: str
    place: OutsidePlace
    can_send: bool
    findings: list[PlaceFinding]
    size_bytes: int
    addresses: list[PlaceAddress]
    hourly_micros: int | None = Field(None, description="Null: nobody knows the price.")
    currency: str | None = None
    price_unknown_because: str | None = None
    is_always_paid: bool = Field(
        description="It costs money for each hour, also without questions."
    )


class CopyWanted(ContractModel):
    place_id: Id
    cost_is_fine: bool = Field(
        False, description="Go on although nobody knows the price. It is in the activity log."
    )


class NewCopy(ContractModel):
    copy_id: Id


class CopyJob(ContractModel):
    job_id: Id


# --- places ---


@router.get("/places", openapi_extra={"x-right": "look"})
def list_places() -> OutsidePlaceList:
    """List the places outside of this app where versions can run too."""
    count = _count_of_copies()
    return OutsidePlaceList(items=[_place(it, count) for it in service().outside.places.every()])


@router.post(
    "/places",
    status_code=201,
    openapi_extra={"x-right": "manage everywhere", "x-audit": ["serving.place_added"]},
)
def add_place(body: PlaceWanted) -> PlaceDetail:
    """Add an account at another place. This allows the connections to its addresses."""
    return _detail(service().outside.places.save(body.name, body.settings, body.secret))


@router.post(
    "/places/needs",
    openapi_extra={
        "x-right": "manage everywhere",
        "x-audit": ONLY_LOOKS,
        "x-no-training-content": "the permissions that the app writes down from these settings",
    },
)
def show_needs(settings: PlaceSettings) -> PlaceNeeds:
    """Return what a place with these settings needs: the computers that the app would connect
    to, and the permissions there."""
    return PlaceNeeds(
        addresses=[PlaceAddress.of(it) for it in addresses(settings)],
        documents=[PlaceDocument(title=it.title, text=it.text) for it in documents(settings)],
    )


@router.get("/places/{place_id}", openapi_extra={"x-right": "manage everywhere"})
def get_place(place_id: Id) -> PlaceDetail:
    """Return the settings of a place. Its secret is not in the answer."""
    return _detail(service().outside.places.get(place_id))


@router.put(
    "/places/{place_id}",
    openapi_extra={"x-right": "manage everywhere", "x-audit": ["serving.place_changed"]},
)
def change_place(place_id: Id, body: PlaceWanted) -> PlaceDetail:
    """Change the settings of a place, or its key. Copies that are there keep running."""
    places = service().outside.places
    place = places.save(body.name, body.settings, body.secret, place_id)
    service().outside.reopen(place_id)
    return _detail(place)


@router.delete(
    "/places/{place_id}",
    status_code=204,
    openapi_extra={"x-right": "manage everywhere", "x-audit": ["serving.place_removed"]},
)
def remove_place(place_id: Id) -> None:
    """Forget a place with its key. It is refused while a copy is there."""
    service().outside.places.remove(place_id)


@router.post(
    "/places/{place_id}/try", openapi_extra={"x-right": "manage everywhere", "x-audit": ONLY_LOOKS}
)
def try_place(place_id: Id) -> PlaceTry:
    """Sign in there, and return the permissions that the account lacks."""
    return PlaceTry(missing_rights=list(service().outside.try_place(place_id)))


# --- copies ---


@router.get("/outside", openapi_extra={"x-right": "look"})
def list_copies(
    project_id: Id | None = None,
    version_id: Annotated[str | None, Query(max_length=100)] = None,
) -> VersionOutsideList:
    """List the copies of released versions at other places, also those that were removed."""
    projects = registry.get(Projects)
    wanted = [project_id] if project_id else [it.id for it in projects.list_projects()]
    lines = {
        line.id: line for it in wanted for line in projects.list_lines(it, include_archived=True)
    }
    rows = [
        row
        for row in service().outside.rows()
        if row.line_id in lines and version_id in (None, row.version_id)
    ]
    running, name_of = outside_job.at_work(), version_names()
    return VersionOutsideList(
        items=[
            _copy(row, lines[row.line_id].name, lines[row.line_id].project_id, name_of, running)
            for row in rows
        ]
    )


@router.get("/versions/{version_id}/places/{place_id}", openapi_extra={"x-right": "look"})
def look_before_sending(version_id: Id, place_id: Id) -> SendForecast:
    """Say what speaks against sending a version to a place, and what it costs there."""
    found = service().outside.look(version_id, place_id)
    price = found.price
    return SendForecast(
        version_name=found.version.name,
        place=_place(found.place, _count_of_copies()),
        can_send=found.is_possible,
        findings=[_finding(it) for it in found.findings],
        size_bytes=found.size,
        addresses=[PlaceAddress.of(it) for it in found.addresses],
        hourly_micros=price.hourly.micros if price.hourly else None,
        currency=price.hourly.currency if price.hourly else None,
        price_unknown_because=price.reason or None,
        is_always_paid=found.place.kind is not PlaceKind.BEDROCK,
    )


@router.post(
    "/versions/{version_id}/outside",
    status_code=202,
    openapi_extra={"x-right": "approve", "x-audit": ["serving.outside_sent"]},
)
def send_copy(version_id: Id, body: CopyWanted) -> NewCopy:
    """Start a job that sends a released version to a place, and starts it there. It costs money
    there until somebody removes it."""
    copy_id = service().outside.send(version_id, body.place_id, cost_is_fine=body.cost_is_fine)
    return NewCopy(copy_id=copy_id)


@router.post(
    "/outside/{copy_id}/{action}",
    status_code=202,
    openapi_extra={
        "x-right": "approve",
        "x-audit": [
            "serving.outside_sent",
            "serving.outside_checked",
            "serving.outside_removed",
        ],
    },
)
def work_on_copy(
    copy_id: Id,
    action: Literal["again", "check", "remove"],
    even_if_used: Annotated[
        bool, Query(description="Remove it although the router sends it questions.")
    ] = False,
) -> CopyJob:
    """Start a job for a copy: try again what did not work, compare its files with those of the
    version, or remove everything there."""
    outside = service().outside
    do: dict[str, Callable[[str], str]] = {
        "again": outside.again,
        What.CHECK: outside.check,
        What.REMOVE: partial(outside.remove, even_if_used=even_if_used),
    }
    return CopyJob(job_id=do[action](copy_id))


@router.delete(
    "/outside/{copy_id}",
    status_code=204,
    openapi_extra={"x-right": "approve", "x-audit": ["serving.outside_removed"]},
)
def dismiss_copy(copy_id: Id) -> None:
    """Note that a person looks after what the app could not remove there."""
    service().outside.dismiss(copy_id)


# --- in the form of the answers ---


def _count_of_copies() -> dict[str, int]:
    found: dict[str, int] = {}
    for row in service().outside.rows():
        if row.removed_at is None:
            found[row.place_id] = found.get(row.place_id, 0) + 1
    return found


def _place(place: Place, count: dict[str, int]) -> OutsidePlace:
    return OutsidePlace(
        id=place.id,
        name=place.name,
        kind=place.kind,
        region=place.region,
        gpu=place.gpu,
        copies=count.get(place.id, 0),
    )


def _detail(place: Place) -> PlaceDetail:
    return PlaceDetail(
        **_place(place, _count_of_copies()).model_dump(),
        settings=place.settings,
        addresses=[PlaceAddress.of(it) for it in addresses(place.settings)],
    )


def _finding(finding: Finding) -> PlaceFinding:
    return PlaceFinding(
        problem=finding.text, next_step=finding.next_step, link=finding.link, stops=finding.stops
    )


def _copy(
    row: OutsideRow,
    line_name: str,
    project_id: str,
    name_of: Callable[[str], str],
    running: dict[str, str],
) -> VersionOutside:
    is_ready = row.state == OutsideState.READY
    closed_because = service().outside.closed_because(row) if is_ready else None
    return VersionOutside(
        id=row.id,
        line_id=row.line_id,
        line_name=line_name,
        project_id=project_id,
        version_id=row.version_id,
        version_name=name_of(row.version_id),
        place_id=row.place_id,
        place_kind=PlaceKind(row.place_kind),
        place_name=row.place_name,
        region=row.region,
        name=row.name,
        state=OutsideState(row.state),
        answers=is_ready and closed_because is None,
        closed_because=closed_because,
        digest=row.digest,
        files=[CopyFile(name=it["name"], sha256=it["sha256"], size=it["size"]) for it in row.files],
        things=[f"{kind}: {name}" for kind, name in row.things.items()],
        cost_is_known=row.cost_confirmed_by is None,
        sent_at=row.created_at,
        ready_at=row.ready_at,
        checked_at=row.checked_at,
        differences=row.differences or [],
        removed_at=row.removed_at,
        left=row.left,
        reason=row.reason,
        next_step=row.next_step,
        job_id=running.get(row.id),
    )
