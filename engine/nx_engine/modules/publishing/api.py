"""Routes of `publishing`. The app adds `/api/v1/publishing` in front of each path.

The first half answers on a team server, the second half in the desktop app.
"""

from __future__ import annotations

from typing import Annotated

import anyio
from fastapi import APIRouter, Query, Request
from pydantic import Field

from nx_engine.contracts.publishing import Origin, PartDamagedError, Publishing
from nx_engine.contracts.registry import FileKind
from nx_engine.core import registry
from nx_engine.core.types import BigInt, ContractModel, Id, UtcDatetime

from . import arrivals, sending
from .models import SendingRow
from .wire import PART_BYTES, Announcement, Arrival, NewArrival, ProjectThere, Welcome

router = APIRouter()

_BUILD = {"x-right": "build"}
_BYTES = {
    "requestBody": {
        "required": True,
        "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
    }
}


# --- On the team server --------------------------------------------------------------------------------------


@router.get("/places", openapi_extra={"x-right": "look"})
def list_places() -> list[ProjectThere]:
    """The projects in which whoever asks may build."""
    return arrivals.places()


@router.post(
    "/arrivals/check",
    openapi_extra=_BUILD
    | {"x-audit": "Changes no data: it says whether the server would take it."},
)
def check_arrival(body: Announcement) -> Welcome:
    """Whether the server would take this version. The refusal names the rule."""
    return arrivals.look(body)


@router.post(
    "/arrivals",
    status_code=201,
    openapi_extra=_BUILD | {"x-audit": ["publishing.arrival_begun"]},
)
def begin_arrival(body: NewArrival) -> Arrival:
    """Begin to upload, or go on with the upload of the same file that broke off."""
    return arrivals.begin(body)


@router.get("/arrivals/{arrival_id}", openapi_extra=_BUILD)
def get_arrival(arrival_id: Id) -> Arrival:
    """How much has arrived, and what became of it."""
    return arrivals.get(arrival_id)


@router.put(
    "/arrivals/{arrival_id}/parts",
    openapi_extra=_BUILD | _BYTES | {"x-audit": "Part of publishing.arrival_begun."},
)
async def add_part(
    arrival_id: Id,
    request: Request,
    start: Annotated[int, Query(ge=0, description="How many bytes were sent before")],
    digest: Annotated[str, Query(pattern=r"^[0-9a-f]{64}$", description="SHA-256 of this part")],
) -> Arrival:
    """Send the next bytes. With a wrong `start`, the answer says how many are there."""
    content = bytearray()
    async for block in request.stream():
        content += block
        if len(content) > PART_BYTES:
            raise PartDamagedError("A part that is larger than the server allows")
    return await anyio.to_thread.run_sync(
        arrivals.add_part, arrival_id, start, digest, bytes(content)
    )


@router.post(
    "/arrivals/{arrival_id}/finish",
    openapi_extra=_BUILD | {"x-audit": ["publishing.version_taken_in"]},
)
def finish_arrival(arrival_id: Id) -> Arrival:
    """Everything was sent. The server compares it with its digest and adds the version as a candidate."""
    return arrivals.finish(arrival_id)


@router.delete(
    "/arrivals/{arrival_id}",
    status_code=204,
    openapi_extra=_BUILD | {"x-audit": ["publishing.arrival_removed"]},
)
def drop_arrival(arrival_id: Id) -> None:
    """Give up. Nothing of the upload stays."""
    arrivals.drop(arrival_id)


class LocalSliceView(ContractModel):
    """One category of a test run of the desktop."""

    name: str
    cases: int
    passed: int


class LocalScoreView(ContractModel):
    """A test result of the desktop. Not official here."""

    run_id: str
    test_set_name: str
    test_set_version: int
    cases: int
    passed: int
    critical_failures: int
    has_blind_cases: bool
    finished_at: UtcDatetime | None
    slices: list[LocalSliceView]


class LocalDecisionView(ContractModel):
    """A decision of the desktop. Not official here."""

    what: str
    is_approved: bool
    reason: str
    decided_by: str
    decided_at: UtcDatetime


class OriginView(ContractModel):
    """Where a version of this server came from."""

    version_id: Id
    line_id: Id
    line_name_there: str
    number_there: int
    published_by: str
    published_at: UtcDatetime
    computer: str
    has_rows: bool
    notes: list[str]
    scores: list[LocalScoreView]
    decisions: list[LocalDecisionView]


class OriginAnswer(ContractModel):
    """Empty for a version that was made here."""

    origin: OriginView | None


@router.get("/origins/{version_id}", openapi_extra={"x-right": "look"})
def get_origin(version_id: Id) -> OriginAnswer:
    """Where a version was published from, with the results and decisions that came along."""
    found = registry.get(Publishing).origin_of(version_id)
    return OriginAnswer(origin=None if found is None else _origin(found))


def _origin(it: Origin) -> OriginView:
    return OriginView(
        version_id=it.version_id,
        line_id=it.line_id,
        line_name_there=it.line_name_there,
        number_there=it.number_there,
        published_by=it.published_by,
        published_at=it.published_at,
        computer=it.computer,
        has_rows=it.has_rows,
        notes=list(it.notes),
        scores=[
            LocalScoreView(
                run_id=score.run_id,
                test_set_name=score.test_set_name,
                test_set_version=score.test_set_version,
                cases=score.cases,
                passed=score.passed,
                critical_failures=score.critical_failures,
                has_blind_cases=score.has_blind_cases,
                finished_at=score.finished_at,
                slices=[
                    LocalSliceView(name=part.name, cases=part.cases, passed=part.passed)
                    for part in score.slices
                ],
            )
            for score in it.scores
        ],
        decisions=[
            LocalDecisionView(
                what=decision.what,
                is_approved=decision.is_approved,
                reason=decision.reason,
                decided_by=decision.decided_by,
                decided_at=decision.decided_at,
            )
            for decision in it.decisions
        ],
    )


# --- In the desktop app --------------------------------------------------------------------------------------


class SentPartView(ContractModel):
    """One thing that goes along."""

    kind: FileKind
    name: str = Field(description="Of a dataset or a test set, and empty for the rest")
    files: int
    size_bytes: BigInt


class StaysHere(ContractModel):
    """Something that does not go along."""

    what: str
    reason: str


class PlanInput(ContractModel):
    """Which version, and whether the training rows and test cases may leave this computer."""

    version_id: Id
    with_rows: bool = True


class PlanView(ContractModel):
    """What would leave this computer. Nothing has left it yet."""

    export_id: Id = Field(description="Exactly this is sent afterwards")
    version_id: Id
    line_name: str
    number: int
    with_rows: bool
    parts: list[SentPartView]
    left_out: list[StaysHere]
    decisions: int
    size_bytes: BigInt


class SendingView(ContractModel):
    """A version on its way to a team server."""

    id: Id
    version_id: Id
    server_id: Id
    server_name: str
    project_there: Id
    project_name_there: str
    line_there: Id | None
    version_there: Id | None
    with_rows: bool
    state: str = Field(description="`sending`, `stopped`, `arrived` or `given_up`")
    size_bytes: BigInt | None
    received_bytes: BigInt
    job_id: Id | None
    problem: str | None
    next_step: str | None
    created_at: UtcDatetime
    changed_at: UtcDatetime


class NewSending(ContractModel):
    """What goes where."""

    export_id: Id = Field(description="From the plan that the user has seen")
    server_id: Id
    place: ProjectThere
    key: str | None = Field(default=None, max_length=100, description="Made for one click")


@router.post(
    "/plans",
    status_code=201,
    openapi_extra=_BUILD | {"x-audit": "`registry` records `registry.version_exported`."},
)
def make_plan(body: PlanInput) -> PlanView:
    """Put together what would be sent, and list it with its size. Asks no server."""
    found = sending.plan(body.version_id, with_rows=body.with_rows)
    return PlanView(
        export_id=found.export_id,
        version_id=found.version_id,
        line_name=found.line_name,
        number=found.number,
        with_rows=found.with_rows,
        parts=[
            SentPartView(kind=it.kind, name=it.name, files=it.files, size_bytes=it.size_bytes)
            for it in found.parts
        ],
        left_out=[StaysHere(what=it.what, reason=it.reason) for it in found.left_out],
        decisions=found.decisions,
        size_bytes=found.size_bytes,
    )


@router.get("/servers/{server_id}/places", openapi_extra=_BUILD)
def list_places_there(server_id: Id) -> list[ProjectThere]:
    """The projects of a team server in which the user may build."""
    return sending.places(server_id)


@router.post(
    "/sendings",
    status_code=201,
    openapi_extra=_BUILD | {"x-audit": ["publishing.version_sent"]},
)
def begin_sending(body: NewSending) -> SendingView:
    """Publish a version. The server says first whether it takes it, and then a job sends it."""
    return _sending(sending.begin(body.export_id, body.server_id, body.place, key=body.key))


@router.get("/sendings", openapi_extra=_BUILD)
def list_sendings(version_id: Id) -> list[SendingView]:
    """Where a version was published, newest first."""
    return [_sending(it) for it in sending.list_for(version_id)]


@router.get("/sendings/{sending_id}", openapi_extra=_BUILD)
def get_sending(sending_id: Id) -> SendingView:
    """How far it is."""
    return _sending(sending.get(sending_id))


@router.post(
    "/sendings/{sending_id}/again",
    openapi_extra=_BUILD | {"x-audit": ["publishing.version_sent"]},
)
def go_on_sending(sending_id: Id) -> SendingView:
    """Go on with a sending that has stopped. What the server has is not sent again."""
    return _sending(sending.again(sending_id))


def _sending(row: SendingRow) -> SendingView:
    return SendingView(
        id=row.id,
        version_id=row.version_id,
        server_id=row.server_id,
        server_name=row.server_name,
        project_there=row.project_there,
        project_name_there=row.project_name_there,
        line_there=row.line_there,
        version_there=row.version_there,
        with_rows=row.with_rows,
        state=row.state,
        size_bytes=row.size_bytes,
        received_bytes=row.received_bytes,
        job_id=row.job_id,
        problem=row.problem,
        next_step=row.next_step,
        created_at=row.created_at,
        changed_at=row.changed_at,
    )
