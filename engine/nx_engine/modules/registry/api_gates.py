"""Routes for the decisions at the important steps."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import GateKind, GateOverride, GateState, Registry
from nx_engine.core import registry as modules
from nx_engine.core.types import ContractModel, Id, Page, UtcDatetime
from nx_engine.core.web import PageQuery
from nx_engine.modules.registry import views_gates as views
from nx_engine.modules.registry.service import RegistryService

router = APIRouter()

Reason = Annotated[str, Field(min_length=1, max_length=2000)]


class ReasonRequest(ContractModel):
    reason: Reason


def real_registry() -> RegistryService:
    service = modules.get(Registry)
    if not isinstance(service, RegistryService):
        raise TypeError("these routes need the real registry")
    return service


@router.post("/versions/{version_id}/release", openapi_extra={"x-audit": ["registry.gate_opened"]})
def ask_release(version_id: Id) -> views.GateView:
    """Open the page where a person decides whether this version may answer real users."""
    registry = real_registry()
    return views.gate_view(registry, registry.ask_release(version_id))


@router.get("/gates")
def list_gates(
    page: PageQuery,
    project_id: Id | None = None,
    kind: Annotated[list[GateKind] | None, Query()] = None,
    state: Annotated[list[GateState] | None, Query()] = None,
) -> Page[views.GateSummary]:
    """List the open questions and the decisions, newest first."""
    found = real_registry().gates.list_gates(
        project_id=project_id,
        kinds=kind or (),
        states=state or (),
        cursor=page.cursor,
        limit=page.limit,
    )
    return Page(
        items=[views.gate_summary(gate) for gate in found.items], next_cursor=found.next_cursor
    )


@router.get("/gates/{gate_id}")
def get_gate(gate_id: Id) -> views.GateView:
    """Return what will change and the evidence of this moment, or the decision that was made."""
    registry = real_registry()
    return views.gate_view(registry, registry.gates.get_gate(gate_id))


class OverrideRequest(ContractModel):
    """Allows a step in spite of its problems, for a limited time."""

    approver_name: Annotated[str, Field(min_length=1, max_length=200)]
    ends_at: UtcDatetime


class DecisionRequest(ContractModel):
    seen: str
    """The `seen` of the page that the person looked at."""
    approve: bool
    reason: Reason
    override: OverrideRequest | None = None


@router.post(
    "/gates/{gate_id}/decision",
    # The right to approve is checked with the decision, together with REG-5.
    openapi_extra={
        "x-right": "look",
        "x-audit": ["registry.gate_approved", "registry.gate_decided"],
    },
)
def decide(gate_id: Id, body: DecisionRequest) -> views.GateView:
    """Approve or refuse a step, with a reason. The answer is stored with what the person saw. When
    the gate needs two people, it stays open after the first approval."""
    override = None
    if body.override is not None:
        override = GateOverride(
            approver_name=body.override.approver_name, ends_at=body.override.ends_at
        )
    registry = real_registry()
    registry.gates.decide(
        gate_id, seen=body.seen, approve=body.approve, reason=body.reason, override=override
    )
    registry.tickets.wake()
    return views.gate_view(registry, registry.gates.get_gate(gate_id))


@router.post("/gates/{gate_id}/withdraw", openapi_extra={"x-audit": ["registry.gate_withdrawn"]})
def withdraw_gate(gate_id: Id, body: ReasonRequest) -> views.GateView:
    """Close a question that needs no answer any more."""
    registry = real_registry()
    gate = registry.gates.withdraw_gate(gate_id, reason=body.reason)
    registry.tickets.wake()
    return views.gate_view(registry, gate)


@router.post("/decisions/{decision_id}/end", openapi_extra={"x-audit": ["registry.decision_ended"]})
def end_decision(decision_id: Id, body: ReasonRequest) -> views.DecisionView:
    """Take the effect of a decision away. Its record stays."""
    return views.decision_view(real_registry().gates.end_decision(decision_id, reason=body.reason))


@router.get("/projects/{project_id}/gates")
def list_gate_settings(project_id: Id) -> list[views.GateSettingView]:
    """Say which steps of this project wait for a decision."""
    modules.get(Projects).get(project_id)  # says so when the caller has no such project
    gates = real_registry().gates
    return [views.setting_view(gates, it) for it in gates.gate_settings(project_id)]


class GateSettingRequest(ContractModel):
    is_on: bool
    approvals_needed: Annotated[int, Field(ge=1, le=2)] | None = None
    """Left out, it stays as it is."""
    reason: Reason


@router.put("/projects/{project_id}/gates/{kind}", openapi_extra={"x-audit": ["registry.gate_set"]})
def set_gate(project_id: Id, kind: GateKind, body: GateSettingRequest) -> views.GateSettingView:
    """Turn the decision at one kind of step on or off for this project."""
    gates = real_registry().gates
    setting = gates.set_gate(
        project_id,
        kind,
        is_on=body.is_on,
        approvals_needed=body.approvals_needed,
        reason=body.reason,
    )
    return views.setting_view(gates, setting)
