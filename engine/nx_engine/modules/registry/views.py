"""What the screens get. Names of other objects are looked up here, and never stored."""

from __future__ import annotations

import csv
import io
import itertools
import json
from collections.abc import Callable, Iterable, Iterator, Sequence
from typing import Literal

from nx_engine.contracts.curation import Curation
from nx_engine.contracts.datasets import Datasets, DatasetsError
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import (
    TAKES_TRAFFIC,
    DatasetRole,
    Direction,
    FileRole,
    GateKind,
    Health,
    KeyState,
    LinkReport,
    Method,
    NodeKind,
    Score,
    ScoreAgainst,
    SignedBy,
    StatusChange,
    Trace,
    TraceGap,
    TraceNode,
    Version,
    VersionOrigin,
    VersionStatus,
    explain_refusal,
)
from nx_engine.contracts.security import Security
from nx_engine.core import registry as modules
from nx_engine.core.errors import NotAvailableError
from nx_engine.core.types import BigInt, ContractModel, UtcDatetime
from nx_engine.modules.registry import ports
from nx_engine.modules.registry.ports import later
from nx_engine.modules.registry.service import RegistryService
from nx_engine.modules.registry.signing import Key
from nx_engine.modules.registry.views_gates import DecisionView, decision_view


class ScoreView(ContractModel):
    against: ScoreAgainst
    slice_name: str | None
    value: float
    low: float
    high: float
    cases: int
    measured_at: UtcDatetime
    evaluation_id: str
    test_set_version_id: str


class HoldView(ContractModel):
    since: UtcDatetime
    reason: str
    by: str


class VersionSummary(ContractModel):
    """One row of the list."""

    id: str
    name: str
    number: int
    line_id: str
    line_name: str
    project_id: str
    is_practice: bool
    """From the practice project, so all of it is made up."""
    status: VersionStatus
    traffic_percent: int
    origin: VersionOrigin
    base_name: str
    method: Method
    owner_name: str
    registered_at: UtcDatetime
    health: Health
    health_reason: str | None
    held: HoldView | None
    """Taken out of service, by the app or by a person."""
    scores: list[ScoreView]
    """Over the whole test set. The detail page has the parts too."""


class LineView(ContractModel):
    id: str
    name: str


class BaseModelView(ContractModel):
    model_id: str
    name: str
    revision: str
    digest: str
    licence: str


class DatasetView(ContractModel):
    dataset_version_id: str
    name: str | None
    """None when the dataset cannot be found any more."""
    digest: str
    role: DatasetRole


class TeacherView(ContractModel):
    model_id: str
    name: str
    terms_version: str | None


class FileView(ContractModel):
    name: str
    digest: str
    size_bytes: BigInt
    role: FileRole


class StatusChangeView(ContractModel):
    before: VersionStatus
    after: VersionStatus
    traffic_before: int
    traffic_after: int
    actor_name: str
    reason: str
    at: UtcDatetime


SignatureState = Literal["signed", "waiting_for_key", "not_signed_yet", "missing"]


class SignatureView(ContractModel):
    state: SignatureState
    """``waiting_for_key``: the user has not confirmed the key that it came with.
    ``not_signed_yet``: that key is trusted, but the signing key was not there at the import."""
    signed_by: SignedBy | None = None
    key_id: str | None = None
    fingerprint: str | None = None
    signed_at: UtcDatetime | None = None
    reason: str | None = None


class ActionView(ContractModel):
    """A change that a person may ask for on the detail page."""

    status: Literal[VersionStatus.CANDIDATE, VersionStatus.RETIRED]
    allowed: bool
    reason: str | None = None
    next_step: str | None = None


class VersionDetail(VersionSummary):
    run_id: str
    revision: int
    base: BaseModelView
    datasets: list[DatasetView]
    teachers: list[TeacherView]
    files: list[FileView]
    settings: dict[str, str | int | float | bool | None]
    precision: str | None
    trained_at: UtcDatetime | None
    parent_version_id: str | None
    note: str | None
    is_adapter: bool
    status_changed_at: UtcDatetime
    can_serve: bool
    serve_reasons: list[str]
    serve_next_step: str | None
    audience_reasons: list[str]
    """Why not everybody who can ask the model may see what it learned from. A version that answers
    real users stays in service, so a person decides."""
    audience_next_step: str | None
    signature: SignatureView
    decisions: list[DecisionView]
    """About its release, newest first."""
    actions: list[ActionView]
    history: list[StatusChangeView]


class KeyView(ContractModel):
    id: str
    fingerprint: str
    label: str
    state: KeyState
    is_own: bool
    on_this_computer: bool
    created_at: UtcDatetime
    decided_at: UtcDatetime | None
    decided_by: str | None


def line_names() -> Callable[[str], str]:
    return ports.line_names(later(lambda: modules.get(Projects)))


def practice_projects() -> Callable[[str], bool]:
    return ports.practice_projects(later(lambda: modules.get(Projects)))


def dataset_name(dataset_version_id: str) -> str | None:
    try:
        found = modules.get(Datasets).get_version(dataset_version_id)
    except (DatasetsError, NotAvailableError):
        return None
    return f"{found.dataset_name}, version {found.number}"


def score_view(score: Score) -> ScoreView:
    return ScoreView(
        against=score.against,
        slice_name=score.slice_name,
        value=score.value,
        low=score.low,
        high=score.high,
        cases=score.cases,
        measured_at=score.measured_at,
        evaluation_id=score.evaluation_id,
        test_set_version_id=score.test_set_version_id,
    )


def summary(
    version: Version, line_name: Callable[[str], str], is_practice: Callable[[str], bool]
) -> VersionSummary:
    return VersionSummary(
        id=version.id,
        name=version.name,
        number=version.number,
        line_id=version.line_id,
        line_name=line_name(version.line_id),
        project_id=version.project_id,
        is_practice=is_practice(version.project_id),
        status=version.status,
        traffic_percent=version.traffic_percent,
        origin=version.origin,
        base_name=version.base.name,
        method=version.method,
        owner_name=version.owner_name,
        registered_at=version.registered_at,
        health=version.health,
        health_reason=version.health_reason,
        held=version.held
        and HoldView(since=version.held.since, reason=version.held.reason, by=version.held.by.name),
        scores=[score_view(s) for s in version.scores if s.slice_name is None],
    )


def detail(service: RegistryService, version_id: str) -> VersionDetail:
    version = service.get(version_id)
    serve = service.can_serve(version_id)
    audience = service.check_audience(version_id)
    fields = summary(version, line_names(), practice_projects()).model_dump()
    fields["scores"] = [score_view(score) for score in version.scores]
    return VersionDetail(
        **fields,
        run_id=version.run_id,
        revision=version.revision,
        base=BaseModelView(
            model_id=version.base.model_id,
            name=version.base.name,
            revision=version.base.revision,
            digest=version.base.digest,
            licence=version.base.licence,
        ),
        datasets=[
            DatasetView(
                dataset_version_id=d.dataset_version_id,
                name=dataset_name(d.dataset_version_id),
                digest=d.digest,
                role=d.role,
            )
            for d in version.datasets
        ],
        teachers=[
            TeacherView(model_id=t.model_id, name=t.name, terms_version=t.terms_version)
            for t in version.teachers
        ],
        files=[
            FileView(name=f.name, digest=f.digest, size_bytes=f.size_bytes, role=f.role)
            for f in version.files
        ],
        settings=dict(version.settings),
        precision=version.precision,
        trained_at=version.trained_at,
        parent_version_id=version.parent_version_id,
        note=version.note,
        is_adapter=version.is_adapter,
        status_changed_at=version.status_changed_at,
        can_serve=serve.allowed,
        serve_reasons=list(serve.reasons),
        serve_next_step=serve.next_step,
        audience_reasons=list(audience.reasons),
        audience_next_step=audience.next_step,
        signature=_signature(service, version),
        decisions=[
            decision_view(one)
            for one in service.gates.decisions_about(version_id, kind=GateKind.PROMOTION)
        ],
        actions=[
            _action(version, VersionStatus.CANDIDATE),
            _action(version, VersionStatus.RETIRED),
        ],
        history=[_change(change) for change in service.history(version_id)],
    )


def _action(
    version: Version, status: Literal[VersionStatus.CANDIDATE, VersionStatus.RETIRED]
) -> ActionView:
    refusal = refuse_by_hand(version, status)
    if refusal is None:
        return ActionView(status=status, allowed=True)
    return ActionView(status=status, allowed=False, reason=refusal[0], next_step=refusal[1])


def refuse_by_hand(version: Version, status: VersionStatus) -> tuple[str, str] | None:
    """A person changes only states without traffic here. Serving and the router move the
    traffic, and they tell the registry when it has moved."""
    if version.status in TAKES_TRAFFIC and status is VersionStatus.CANDIDATE:
        return (
            f"{version.name} takes {version.traffic_percent}% of the traffic of its line.",
            "Move its traffic to another version first, or stop its rollout.",
        )
    return explain_refusal(version.status, status)


def _signature(service: RegistryService, version: Version) -> SignatureView:
    found = service.signer.info(version.id)
    if found is None:
        return SignatureView(state="missing")
    if found.signed_by is not None:
        state: SignatureState = "signed"
    else:
        state = "not_signed_yet" if found.is_trusted else "waiting_for_key"
    return SignatureView(
        state=state,
        signed_by=found.signed_by,
        key_id=found.key_id,
        fingerprint=found.fingerprint,
        signed_at=found.signed_at,
        reason=found.reason,
    )


def _change(change: StatusChange) -> StatusChangeView:
    return StatusChangeView(
        before=change.before,
        after=change.after,
        traffic_before=change.traffic_before,
        traffic_after=change.traffic_after,
        actor_name=change.actor.name,
        reason=change.reason,
        at=change.at,
    )


def key_view(key: Key) -> KeyView:
    return KeyView(
        id=key.id,
        fingerprint=key.fingerprint,
        label=key.label,
        state=key.state,
        is_own=key.is_own,
        on_this_computer=key.on_this_computer,
        created_at=key.created_at,
        decided_at=key.decided_at,
        decided_by=key.decided_by,
    )


# Traces


class NodeView(ContractModel):
    kind: NodeKind
    id: str
    label: str
    digest: str | None
    object_version: str | None
    deleted: bool
    screen_path: str | None
    rows: int | None
    """How many rows it gave to the datasets in this trace. None when that does not apply."""


class EdgeView(ContractModel):
    source_kind: NodeKind
    source_id: str
    target_kind: NodeKind
    target_id: str
    rows: int | None


class GroupView(ContractModel):
    kind: NodeKind
    count: int


class GapView(ContractModel):
    kind: NodeKind
    id: str
    reason: str
    is_error: bool


class TraceView(ContractModel):
    root: NodeView
    direction: Direction
    is_complete: bool
    groups: list[GroupView]
    nodes: list[NodeView]
    edges: list[EdgeView]
    gaps: list[GapView]
    next_cursor: str | None


class LinkReportView(ContractModel):
    checked_at: UtcDatetime
    versions: int
    datasets: int
    documents: int
    gaps: list[GapView]


class PassageView(ContractModel):
    """The text that a row was made from."""

    chunk_id: str
    document_id: str
    document_name: str
    document_version: str
    headings: list[str]
    text: str


def trace_view(trace: Trace) -> TraceView:
    rows: dict[tuple[NodeKind, str], int] = {}
    for edge in trace.edges:
        if edge.rows is not None:
            key = (edge.source_kind, edge.source_id)
            rows[key] = rows.get(key, 0) + edge.rows
    return TraceView(
        root=node_view(trace.root, rows.get((trace.root.kind, trace.root.id))),
        direction=trace.direction,
        is_complete=trace.is_complete,
        groups=[GroupView(kind=group.kind, count=group.count) for group in trace.groups],
        nodes=[node_view(node, rows.get((node.kind, node.id))) for node in trace.nodes],
        edges=[
            EdgeView(
                source_kind=edge.source_kind,
                source_id=edge.source_id,
                target_kind=edge.target_kind,
                target_id=edge.target_id,
                rows=edge.rows,
            )
            for edge in trace.edges
        ],
        gaps=[_gap_view(gap) for gap in trace.gaps],
        next_cursor=trace.next_cursor,
    )


def node_view(node: TraceNode, rows: int | None = None) -> NodeView:
    return NodeView(
        kind=node.kind,
        id=node.id,
        label=node.label,
        digest=node.digest,
        object_version=node.object_version,
        deleted=node.deleted,
        screen_path=node.screen_path,
        rows=rows,
    )


def _gap_view(gap: TraceGap) -> GapView:
    return GapView(kind=gap.kind, id=gap.id, reason=gap.reason, is_error=gap.is_error)


def link_report_view(report: LinkReport) -> LinkReportView:
    return LinkReportView(
        checked_at=report.checked_at,
        versions=report.versions,
        datasets=report.datasets,
        documents=report.documents,
        gaps=[_gap_view(gap) for gap in report.gaps],
    )


def passage(chunk_id: str) -> PassageView:
    chunk = modules.get(Curation).get_chunk(chunk_id)
    modules.get(Security).audit.record_read("chunk", chunk_id, project_id=chunk.project_id)
    return PassageView(
        chunk_id=chunk.id,
        document_id=chunk.document_id,
        document_name=chunk.document_name,
        document_version=chunk.document_version,
        headings=list(chunk.heading_path),
        text=chunk.text,
    )


# Export of a trace

_COLUMNS = ("kind", "id", "name", "version", "sha256", "deleted_at_source")


def trace_csv(trace: Trace, batches: Iterable[Sequence[TraceNode]]) -> Iterator[str]:
    """One line for each node, the root first."""
    yield _csv_lines([_COLUMNS])
    for batch in itertools.chain([[trace.root]], batches):
        yield _csv_lines(
            [
                (
                    node.kind.value,
                    node.id,
                    node.label,
                    node.object_version or "",
                    node.digest or "",
                    "yes" if node.deleted else "no",
                )
                for node in batch
            ]
        )


def _csv_lines(rows: Iterable[Sequence[str]]) -> str:
    out = io.StringIO()
    csv.writer(out).writerows([_as_text(value) for value in row] for row in rows)
    return out.getvalue()


def _as_text(value: str) -> str:
    """A spreadsheet runs a cell that starts with one of these as a formula, and the names of
    documents come from outside. The quote makes it plain text."""
    return f"'{value}" if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def trace_json(trace: Trace, batches: Iterable[Sequence[TraceNode]]) -> Iterator[str]:
    view = trace_view(trace)
    head = {
        "format": "nx.trace/v1",
        "root": view.root.model_dump(mode="json", exclude={"rows", "screen_path"}),
        "direction": view.direction.value,
        "is_complete": view.is_complete,
        "groups": {group.kind.value: group.count for group in view.groups},
        "gaps": [gap.model_dump(mode="json") for gap in view.gaps],
    }
    yield json.dumps(head, ensure_ascii=False)[:-1] + ', "nodes": ['
    separator = "\n"
    for batch in batches:
        for node in batch:
            data = node_view(node).model_dump(mode="json", exclude={"rows", "screen_path"})
            yield separator + json.dumps(data, ensure_ascii=False)
            separator = ",\n"
    yield "\n]}\n"
