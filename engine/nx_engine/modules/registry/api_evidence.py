"""Routes for the signed evidence packs of a version, and for the charts that go into the next
one (REG-6)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Response
from pydantic import Field

from nx_engine.core.types import ContractModel, Id, UtcDatetime
from nx_engine.modules.registry.api_exports import disposition
from nx_engine.modules.registry.api_gates import real_registry
from nx_engine.modules.registry.packs import (
    CHECK_PAGE,
    MAX_PICTURE,
    MAX_TABLE,
    AttachedChart,
    EvidenceState,
    NewChart,
    Pack,
)

router = APIRouter()


class EvidenceNoteView(ContractModel):
    at: UtcDatetime
    what: str
    reason: str
    by: str


class EvidencePackView(ContractModel):
    id: str
    decision_id: str
    file_name: str
    size_bytes: int
    digest: str
    fingerprint: str
    """Of the key that signed it. Whoever checks the pack compares it."""
    made_at: UtcDatetime
    state: EvidenceState
    missing: list[str]
    """Parts that could not be read when the pack was made. The pack names them too."""
    notes: list[EvidenceNoteView]
    """What happened after the release. The pack itself never changes."""


class EvidenceChartView(ContractModel):
    id: str
    chart_id: str
    title: str
    finding: str
    attached_by: str
    attached_at: UtcDatetime


class VersionEvidence(ContractModel):
    packs: list[EvidencePackView]
    """The newest first. Each release has one."""
    charts: list[EvidenceChartView]
    """They go into the pack of the next release."""


class ChartRequest(ContractModel):
    chart_id: Annotated[str, Field(min_length=1, max_length=200)]
    title: Annotated[str, Field(min_length=1, max_length=500)]
    finding: Annotated[str, Field(min_length=1, max_length=2000)]
    png_base64: Annotated[str, Field(max_length=MAX_PICTURE * 4 // 3 + 4)]
    table_csv: Annotated[str, Field(max_length=MAX_TABLE)]


@router.get("/versions/{version_id}/evidence")
def get_evidence(version_id: Id) -> VersionEvidence:
    """The signed evidence packs of a version, and the charts that somebody attached."""
    service = real_registry()
    service.get(version_id)
    return VersionEvidence(
        packs=[_pack(pack) for pack in service.packs.list_packs(version_id)],
        charts=[_chart(chart) for chart in service.packs.charts(version_id)],
    )


@router.get("/evidence/check-page", response_class=Response)
def get_check_page() -> Response:
    """The page that checks a pack in a browser, without the app and without a network."""
    return Response(
        CHECK_PAGE.read_bytes(),
        media_type="text/html; charset=utf-8",
        headers={"Content-Disposition": disposition("check-evidence.html")},
    )


@router.get("/evidence/{pack_id}/file", response_class=Response)
def get_evidence_file(pack_id: Id) -> Response:
    """The signed ZIP file, only when it is exactly as it was signed."""
    pack, data = real_registry().packs.read(pack_id)
    return _zip(pack.file_name, data)


@router.get("/evidence/{pack_id}/notes", response_class=Response)
def get_evidence_notes(pack_id: Id) -> Response:
    """What happened after the release, as a signed ZIP file of its own."""
    return _zip(*real_registry().packs.notes_file(pack_id))


@router.post(
    "/versions/{version_id}/charts",
    status_code=201,
    openapi_extra={"x-audit": ["registry.chart_attached"]},
)
def attach_chart(version_id: Id, body: ChartRequest) -> EvidenceChartView:
    """The same chart again takes the place of the older one."""
    return _chart(real_registry().packs.attach(version_id, NewChart(**body.model_dump())))


@router.delete(
    "/charts/{chart_id}",
    status_code=204,
    openapi_extra={"x-audit": ["registry.chart_detached"]},
)
def detach_chart(chart_id: Id) -> None:
    """Packs that were made before keep the chart."""
    real_registry().packs.detach(chart_id)


def _zip(name: str, data: bytes) -> Response:
    headers = {"Content-Disposition": disposition(name)}
    return Response(data, media_type="application/zip", headers=headers)


def _pack(pack: Pack) -> EvidencePackView:
    return EvidencePackView(
        id=pack.id,
        decision_id=pack.decision_id,
        file_name=pack.file_name,
        size_bytes=pack.size_bytes,
        digest=pack.digest,
        fingerprint=pack.fingerprint,
        made_at=pack.made_at,
        state=pack.state,
        missing=list(pack.missing),
        notes=[
            EvidenceNoteView(at=it.at, what=it.what, reason=it.reason, by=it.by)
            for it in pack.notes
        ],
    )


def _chart(chart: AttachedChart) -> EvidenceChartView:
    return EvidenceChartView(
        id=chart.id,
        chart_id=chart.chart_id,
        title=chart.title,
        finding=chart.finding,
        attached_by=chart.attached_by,
        attached_at=chart.attached_at,
    )
