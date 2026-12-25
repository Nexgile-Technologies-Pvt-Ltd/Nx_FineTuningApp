"""Routes of ``registry``. The app adds ``/api/v1/registry`` in front of each path."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Query
from fastapi.responses import StreamingResponse
from pydantic import Field

from nx_engine.contracts.registry import (
    Direction,
    NodeKind,
    StatusChangeRefusedError,
    VersionStatus,
)
from nx_engine.contracts.security import Actor, Security
from nx_engine.core import registry as modules
from nx_engine.core.types import ContractModel, Id, Page
from nx_engine.core.web import PageQuery
from nx_engine.modules.registry import (
    api_approvers,
    api_cards,
    api_evidence,
    api_exports,
    api_gates,
    views,
)
from nx_engine.modules.registry.api_gates import Reason, ReasonRequest, real_registry
from nx_engine.modules.registry.service import run_registrar

router = APIRouter()
router.include_router(api_gates.router)
router.include_router(api_approvers.router)
router.include_router(api_exports.router)
router.include_router(api_evidence.router)
router.include_router(api_cards.router)

_service = real_registry


def _who() -> Actor:
    return modules.get(Security).identity.current()


# Versions


@router.get("/lines")
def list_lines(project_id: Id | None = None) -> list[views.LineView]:
    """List the model lines that have a version, for the filter of the list."""
    name_of = views.line_names()
    lines = [views.LineView(id=line, name=name_of(line)) for line in _service().lines(project_id)]
    return sorted(lines, key=lambda line: line.name.casefold())


@router.get("/versions")
def list_versions(
    page: PageQuery,
    project_id: Id | None = None,
    line_id: Id | None = None,
    run_id: Id | None = None,
    status: Annotated[list[VersionStatus] | None, Query()] = None,
) -> Page[views.VersionSummary]:
    """List the versions of all model lines, newest first. A training run has one or none."""
    found = _service().find_versions(
        page, project_id=project_id, line_id=line_id, run_id=run_id, statuses=status or ()
    )
    line_name, is_practice = views.line_names(), views.practice_projects()
    return Page(
        items=[views.summary(version, line_name, is_practice) for version in found.items],
        next_cursor=found.next_cursor,
    )


@router.get("/versions/{version_id}")
def get_version(version_id: Id) -> views.VersionDetail:
    """Return one version with everything it was made of, and its history."""
    return views.detail(_service(), version_id)


class StatusRequest(ContractModel):
    """A change of state that moves no traffic."""

    status: Literal[VersionStatus.CANDIDATE, VersionStatus.RETIRED]
    reason: Reason
    expected_revision: int
    """The `revision` on the screen. A change in between is then not overwritten."""


@router.post(
    "/versions/{version_id}/status", openapi_extra={"x-audit": ["registry.status_changed"]}
)
def change_status(version_id: Id, body: StatusRequest) -> views.VersionDetail:
    """Retire a version, or make it a candidate again. Traffic is moved by serving and the router."""
    service = _service()
    refusal = views.refuse_by_hand(service.get(version_id), body.status)
    if refusal is not None:
        raise StatusChangeRefusedError(refusal[0], next_step=refusal[1])
    service.set_status(
        version_id, body.status, reason=body.reason, expected_revision=body.expected_revision
    )
    return views.detail(service, version_id)


class HoldRequest(ContractModel):
    is_held: bool
    """True takes the version out of service at once. False lets it answer again."""
    reason: Reason


@router.post(
    "/versions/{version_id}/hold",
    openapi_extra={
        "x-right": "approve",
        "x-audit": ["registry.version_held_back", "registry.version_let_answer"],
    },
)
def change_hold(version_id: Id, body: HoldRequest) -> views.VersionDetail:
    """Hold a version back, so that it answers no real user, or let it answer again."""
    service = _service()
    change = service.hold_back if body.is_held else service.let_answer
    change(version_id, reason=body.reason, actor=_who())
    return views.detail(service, version_id)


@router.post(
    "/versions/{version_id}/check",
    openapi_extra={"x-audit": ["registry.version_damaged", "registry.version_repaired"]},
)
def check_files(version_id: Id) -> views.VersionDetail:
    """Read every file of a version again, and mark the version when one is missing or changed."""
    service = _service()
    service.check_files(version_id)
    return views.detail(service, version_id)


# Signatures and keys


@router.post("/versions/{version_id}/sign", openapi_extra={"x-audit": ["registry.version_signed"]})
def sign_version(version_id: Id, body: ReasonRequest) -> views.VersionDetail:
    """Sign a version that was made here, for example one from before signatures existed."""
    service = _service()
    service.check_not_own_work(version_id)
    service.signer.sign_own(version_id, reason=body.reason)
    return views.detail(service, version_id)


@router.post(
    "/versions/{version_id}/accept", openapi_extra={"x-audit": ["registry.version_signed"]}
)
def accept_import(version_id: Id, body: ReasonRequest) -> views.VersionDetail:
    """Accept a version from outside that has no signature of a known key."""
    service = _service()
    service.check_not_own_work(version_id)
    service.signer.accept_import(version_id, reason=body.reason)
    return views.detail(service, version_id)


@router.post("/runs/{run_id}/version", openapi_extra={"x-audit": ["registry.version_registered"]})
def register_run(run_id: Id, body: ReasonRequest) -> views.VersionDetail:
    """Make a version from a training run that ended. A run that succeeded gets one by itself.
    This is for a run that failed or was cancelled, and left a checkpoint. The reason is shown
    on the page of the version."""
    version = run_registrar().register_by_hand(run_id, body.reason)
    return views.detail(_service(), version.id)


@router.get("/keys")
def list_keys() -> list[views.KeyView]:
    """List the signing keys of this workspace, and the keys that came with imports."""
    return [views.key_view(key) for key in _service().signer.list_keys()]


class NewKeyRequest(ContractModel):
    reason: Reason
    session_only: bool = False
    """Keep the key only until the app closes. For a computer without a secret store."""


@router.post("/keys", status_code=201, openapi_extra={"x-audit": ["registry.key_created"]})
def create_key(body: NewKeyRequest) -> views.KeyView:
    """Make a new signing key. The old one stays, to check what was signed with it."""
    return views.key_view(
        _service().signer.create_key(reason=body.reason, session_only=body.session_only)
    )


class KeyDecisionRequest(ContractModel):
    trust: bool
    reason: Reason
    label: Annotated[str, Field(max_length=200)] | None = None


@router.post(
    "/keys/{key_id}/decision",
    openapi_extra={"x-audit": ["registry.key_trusted", "registry.key_refused"]},
)
def decide_key(key_id: str, body: KeyDecisionRequest) -> views.KeyView:
    """Confirm the key of another workspace, or stop trusting it."""
    return views.key_view(
        _service().signer.decide_key(key_id, trust=body.trust, label=body.label, reason=body.reason)
    )


# Lineage


@router.get("/trace")
def get_trace(
    page: PageQuery,
    id: Annotated[str, Query(min_length=1, max_length=2000)],
    direction: Direction,
    kind: NodeKind | None = None,
    only: Annotated[list[NodeKind] | None, Query()] = None,
) -> views.TraceView:
    """Follow the links from one object: back to what it was made from, or forward to what it went into."""
    return views.trace_view(
        _service().trace(
            id, direction, kind=kind, only=only or (), cursor=page.cursor, limit=page.limit
        )
    )


@router.get("/trace/export")
def export_trace(
    id: Annotated[str, Query(min_length=1, max_length=2000)],
    direction: Direction,
    format: Literal["csv", "json"],
    kind: NodeKind | None = None,
) -> StreamingResponse:
    """Return every object of a trace as one file."""
    trace, batches = _service().lineage.everything(id, direction, kind=kind)
    write = views.trace_csv if format == "csv" else views.trace_json
    media_type = "text/csv; charset=utf-8" if format == "csv" else "application/json"
    return StreamingResponse(write(trace, batches), media_type=media_type)


@router.get("/trace/passages/{chunk_id}")
def get_passage(chunk_id: str) -> views.PassageView:
    """Return the text of one source passage. The activity log keeps that it was read."""
    return views.passage(chunk_id)


@router.get("/links")
def get_link_check() -> views.LinkReportView | None:
    """Return what the last daily check of all links found, or nothing before the first one."""
    report = _service().lineage.last_check()
    return None if report is None else views.link_report_view(report)


@router.post(
    "/links/check",
    openapi_extra={"x-audit": "Changes nothing: it compares links and keeps its own result."},
)
def check_links() -> views.LinkReportView:
    """Follow every link now, instead of waiting for the daily check."""
    return views.link_report_view(_service().check_links())
