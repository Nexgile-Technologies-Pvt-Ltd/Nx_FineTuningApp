"""What the screens of the decisions get."""

from __future__ import annotations

from nx_engine.contracts.projects import Projects, ProjectsError
from nx_engine.contracts.registry import (
    MAX_OVERRIDE,
    Gate,
    GateDecision,
    GateKind,
    GateSetting,
    GateState,
)
from nx_engine.core import registry as modules
from nx_engine.core.errors import NotAvailableError
from nx_engine.core.types import ContractModel, UtcDatetime, utc_now


class SubjectView(ContractModel):
    type: str
    id: str
    name: str
    version: str


class ChangeView(ContractModel):
    what: str
    before: str | None
    after: str | None


class EvidenceView(ContractModel):
    label: str
    value: str
    is_ok: bool | None
    ref: str | None
    screen_path: str | None


class ProblemView(ContractModel):
    id: str
    reason: str


class DecisionView(ContractModel):
    id: str
    gate_id: str
    title: str
    is_approved: bool
    is_valid: bool
    """False when it was refused, has ended, or its override is over."""
    reason: str
    requested_by: str
    decided_by: str
    same_person: bool
    decided_at: UtcDatetime
    is_automatic: bool
    override_by: str | None
    override_ends_at: UtcDatetime | None
    ended_at: UtcDatetime | None
    end_reason: str | None


class GateSummary(ContractModel):
    """One row of the list."""

    id: str
    kind: GateKind
    state: GateState
    title: str
    project_id: str
    problem_count: int
    opened_by: str
    opened_at: UtcDatetime
    changed_at: UtcDatetime
    decision: DecisionView | None


class GateView(GateSummary):
    project_name: str
    line_id: str | None
    subjects: list[SubjectView]
    changes: list[ChangeView]
    evidence: list[EvidenceView]
    problems: list[ProblemView]
    screen_path: str | None
    seen: str
    """Send it back with the answer. The answer is refused when the page changed since."""
    override_ends_before: UtcDatetime
    """The latest end that an override can have."""


class GateSettingView(ContractModel):
    kind: GateKind
    is_on: bool
    is_used: bool
    """False for a gate that nothing asks for yet."""
    reason: str | None
    changed_by: str | None
    changed_at: UtcDatetime | None


def decision_view(decision: GateDecision) -> DecisionView:
    override = decision.override
    return DecisionView(
        id=decision.id,
        gate_id=decision.gate_id,
        title=decision.request.title,
        is_approved=decision.is_approved,
        is_valid=decision.is_valid(utc_now()),
        reason=decision.reason,
        requested_by=decision.requested_by.name,
        decided_by=decision.decided_by.name,
        same_person=decision.same_person,
        decided_at=decision.decided_at,
        is_automatic=decision.is_automatic,
        override_by=None if override is None else override.approver_name,
        override_ends_at=None if override is None else override.ends_at,
        ended_at=decision.ended_at,
        end_reason=decision.end_reason,
    )


def gate_summary(gate: Gate) -> GateSummary:
    return GateSummary(
        id=gate.id,
        kind=gate.request.kind,
        state=gate.state,
        title=gate.request.title,
        project_id=gate.request.project_id,
        problem_count=len(gate.request.problems),
        opened_by=gate.opened_by.name,
        opened_at=gate.opened_at,
        changed_at=gate.changed_at,
        decision=None if gate.decision is None else decision_view(gate.decision),
    )


def gate_view(gate: Gate) -> GateView:
    request = gate.request
    return GateView(
        **dict(gate_summary(gate)),
        project_name=_project_name(request.project_id),
        line_id=request.line_id,
        subjects=[
            SubjectView(type=it.type, id=it.id, name=it.name, version=it.version)
            for it in request.subjects
        ],
        changes=[
            ChangeView(what=it.what, before=it.before, after=it.after) for it in request.changes
        ],
        evidence=[
            EvidenceView(
                label=it.label,
                value=it.value,
                is_ok=it.is_ok,
                ref=it.ref,
                screen_path=it.screen_path,
            )
            for it in request.evidence
        ],
        problems=[ProblemView(id=it.id, reason=it.reason) for it in request.problems],
        screen_path=request.screen_path,
        seen=request.digest,
        override_ends_before=utc_now() + MAX_OVERRIDE,
    )


def setting_view(setting: GateSetting) -> GateSettingView:
    return GateSettingView(
        kind=setting.kind,
        is_on=setting.is_on,
        is_used=setting.kind is not GateKind.REFRESH,
        reason=setting.reason,
        changed_by=None if setting.changed_by is None else setting.changed_by.name,
        changed_at=setting.changed_at,
    )


def _project_name(project_id: str) -> str:
    try:
        return modules.get(Projects).get(project_id).name
    except (ProjectsError, NotAvailableError):
        return project_id
