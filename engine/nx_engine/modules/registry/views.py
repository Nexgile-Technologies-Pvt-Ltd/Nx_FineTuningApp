"""What the screens get. Names of other objects are looked up here, and never stored."""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from nx_engine.contracts.datasets import Datasets, DatasetsError
from nx_engine.contracts.projects import Projects, ProjectsError
from nx_engine.contracts.registry import (
    TAKES_TRAFFIC,
    DatasetRole,
    FileRole,
    Health,
    Method,
    Score,
    ScoreAgainst,
    SignedBy,
    StatusChange,
    Version,
    VersionOrigin,
    VersionStatus,
    explain_refusal,
)
from nx_engine.core import registry as modules
from nx_engine.core.errors import NotAvailableError
from nx_engine.core.types import BigInt, ContractModel, UtcDatetime
from nx_engine.modules.registry.service import RegistryService
from nx_engine.modules.registry.signing import Key, KeyState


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


class VersionSummary(ContractModel):
    """One row of the list."""

    id: str
    name: str
    number: int
    line_id: str
    line_name: str
    project_id: str
    status: VersionStatus
    traffic_percent: int
    origin: VersionOrigin
    base_name: str
    method: Method
    owner_name: str
    registered_at: UtcDatetime
    health: Health
    health_reason: str | None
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


class SignatureView(ContractModel):
    state: Literal["signed", "waiting_for_key", "missing"]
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
    signature: SignatureView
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
    """Asks for each name once. A line that is gone keeps its versions, shown by its ID."""
    known: dict[str, str] = {}

    def name_of(line_id: str) -> str:
        if line_id not in known:
            try:
                known[line_id] = modules.get(Projects).get_line(line_id).name
            except (ProjectsError, NotAvailableError):
                known[line_id] = line_id
        return known[line_id]

    return name_of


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


def summary(version: Version, line_name: Callable[[str], str]) -> VersionSummary:
    return VersionSummary(
        id=version.id,
        name=version.name,
        number=version.number,
        line_id=version.line_id,
        line_name=line_name(version.line_id),
        project_id=version.project_id,
        status=version.status,
        traffic_percent=version.traffic_percent,
        origin=version.origin,
        base_name=version.base.name,
        method=version.method,
        owner_name=version.owner_name,
        registered_at=version.registered_at,
        health=version.health,
        health_reason=version.health_reason,
        scores=[score_view(s) for s in version.scores if s.slice_name is None],
    )


def detail(service: RegistryService, version_id: str) -> VersionDetail:
    version = service.get(version_id)
    serve = service.can_serve(version_id)
    fields = summary(version, line_names()).model_dump()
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
        signature=_signature(service, version),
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
    return SignatureView(
        state="waiting_for_key" if found.signed_by is None else "signed",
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
