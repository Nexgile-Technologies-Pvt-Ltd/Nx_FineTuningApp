"""Routes of `catalogue`. The app adds `/api/v1/catalogue` in front of each path."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Sequence
from datetime import date
from typing import Annotated, Any, cast

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.contracts.catalogue import (
    NOT_LEGAL_ADVICE,
    Catalogue,
    DecisionCode,
    Fact,
    Licence,
    LicenceClass,
    LicenceDecision,
    ModelEntry,
    ModelKind,
    ModelUse,
    Purpose,
)
from nx_engine.contracts.compute import Compute
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, UtcDatetime
from nx_engine.modules.catalogue.approvals import (
    MAX_DOCUMENT_BYTES,
    ApprovalError,
    NewApproval,
    confirmation_statement,
)
from nx_engine.modules.catalogue.gate import terms_of
from nx_engine.modules.catalogue.records import (
    Approval,
    Rule,
    RuleChange,
    RuleEffect,
    RuleField,
    Scope,
    ScopeKind,
)
from nx_engine.modules.catalogue.search import (
    Answer,
    ModelFilter,
    RunsHere,
    facets,
    matches,
    runs_here,
)
from nx_engine.modules.catalogue.service import CatalogueService

router = APIRouter()


def _service() -> CatalogueService:
    """These routes exist only while the real module is enabled, so the real one answers."""
    return cast(CatalogueService, registry.get(Catalogue))


# --- what the screens get --------------------------------------------------


class FactOut[T](ContractModel):
    """One fact with its source. `value` is null when nobody could find it out."""

    value: T | None
    source_url: str | None
    read_on: date | None
    note: str | None


class ConditionOut(ContractModel):
    id: str
    text: str
    source_url: str


class LicenceOut(ContractModel):
    name: str
    licence_class: LicenceClass
    version: str
    url: str
    read_on: date
    summary: str
    conditions: list[ConditionOut]


class RunsHereOut(ContractModel):
    result: RunsHere
    reason: str
    needed_bytes: int | None


class ModelRow(ContractModel):
    """One line of the list."""

    id: str
    name: str
    kind: ModelKind
    use: ModelUse
    provider: str | None = Field(description="The service of a hosted model, for example “openai”.")
    publisher: str | None
    origin_country: str | None
    parameters: int | None
    context_length: int | None
    download_bytes: int | None
    licence: str | None
    licence_class: LicenceClass
    blocked_because: str | None = Field(description="Set when a rule blocks this model here.")
    runs_here: RunsHereOut
    sample_data: bool


class ModelList(ContractModel):
    items: list[ModelRow]
    released_on: date = Field(description="The day on which the installed list was made.")
    blocked_count: int = Field(description="How many models the rules hide from this list.")


class FacetsOut(ContractModel):
    licences: list[str]
    publishers: list[str]
    origins: list[str]


class DecisionOut(ContractModel):
    """The answer of the licence gate. It is not legal advice."""

    allowed: bool
    code: DecisionCode
    model_id: str
    purpose: Purpose
    reason: str
    next_step: str
    terms_name: str | None
    terms_version: str | None
    terms_url: str | None
    terms_read_on: date | None
    approval_id: str | None
    approved_by: str | None
    approval_ends_on: date | None
    unconfirmed_conditions: list[ConditionOut]
    warnings: list[str]
    note: str


class StepOut(ContractModel):
    model_id: str
    model_name: str
    weights_licence: LicenceOut | None
    code_licence: LicenceOut | None


class ModelDetails(ContractModel):
    id: str
    name: str
    kind: ModelKind
    use: ModelUse
    provider: str | None
    publisher: FactOut[str]
    origin_country: FactOut[str]
    parameters: FactOut[int]
    active_parameters: FactOut[int]
    context_length: FactOut[int]
    max_output_tokens: FactOut[int]
    download_bytes: FactOut[int]
    gpu_need: FactOut[str]
    trained_on_restricted_output: FactOut[bool]
    retires_on: FactOut[date]
    terms: list[LicenceOut] = Field(description="Every licence that applies, the strictest first.")
    further_terms: list[LicenceOut] = Field(
        description="Terms on another route to the same model, such as a marketplace."
    )
    repository: str | None
    revision: str | None
    aliases: list[str]
    chain: list[StepOut]
    runs_here: RunsHereOut
    decisions: list[DecisionOut] = Field(description="One for each of the four purposes.")
    approvals: list[ApprovalOut]
    sample_data: bool


class ScopeIn(ContractModel):
    kind: ScopeKind
    id: str | None = Field(default=None, max_length=200)

    def to_scope(self) -> Scope:
        if (self.kind is ScopeKind.WORKSPACE) != (not self.id):
            raise ApprovalError(
                "Every place except the whole workspace needs its name.",
                next_step="Choose the project, the model line or the business unit.",
            )
        return Scope(kind=self.kind, id=self.id or None)


class RuleIn(ContractModel):
    effect: RuleEffect
    field: RuleField
    value: str = Field(max_length=300)
    reason: str = Field(max_length=300)
    scope: ScopeIn


class RuleOut(ContractModel):
    id: str
    effect: RuleEffect
    field: RuleField
    value: str
    reason: str
    scope_kind: ScopeKind
    scope_id: str | None
    created_at: UtcDatetime | None
    built_in: bool
    lifted: bool = False


class AffectedLineOut(ContractModel):
    line_id: str
    line_name: str
    model_id: str
    purpose: Purpose
    before: DecisionCode
    after: DecisionCode


class RuleChangeOut(ContractModel):
    rule: RuleOut
    affected: list[AffectedLineOut]


class CheckIn(ContractModel):
    model_id: str = Field(max_length=300)
    purpose: Purpose
    project_id: str | None = None
    line_id: str | None = None


class ApprovalIn(ContractModel):
    model_id: str = Field(max_length=300)
    scope: ScopeIn
    document_name: str = Field(max_length=200)
    document_base64: str = Field(max_length=MAX_DOCUMENT_BYTES * 4 // 3 + 4)
    approved_by: str = Field(max_length=200)
    confirmed_by: str = Field(max_length=200)
    starts_on: date
    ends_on: date
    confirmed_statement: str = Field(
        default="", description="The sentence from `/approvals/statement` that was confirmed."
    )


class ApprovalOut(ContractModel):
    id: str
    model_id: str
    scope_kind: ScopeKind
    scope_id: str | None
    document_name: str
    document_digest: str
    document_bytes: int
    approved_by: str
    confirmed_by: str
    starts_on: date
    ends_on: date
    terms_name: str
    terms_version: str
    created_at: UtcDatetime
    revoked_at: UtcDatetime | None
    revoked_reason: str | None


class Statement(ContractModel):
    """What the person has to confirm, because the app cannot judge the document."""

    text: str


class Reason(ContractModel):
    reason: str = Field(max_length=300)


# --- models ----------------------------------------------------------------


@router.get("/models")
def list_models(
    project_id: str | None = None,
    text: Annotated[str, Query(max_length=200)] = "",
    kind: Annotated[list[ModelKind] | None, Query()] = None,
    use: Annotated[list[ModelUse] | None, Query()] = None,
    licence: Annotated[list[str] | None, Query()] = None,
    publisher: Annotated[list[str] | None, Query()] = None,
    origin: Annotated[list[str] | None, Query()] = None,
    min_parameters: Annotated[int | None, Query(ge=0)] = None,
    max_parameters: Annotated[int | None, Query(ge=0)] = None,
    runs_on_this_computer: bool = False,
    include_blocked: bool = False,
) -> ModelList:
    """List the models with their most important facts. The list is short, so it has no pages."""
    service, compute = _service(), registry.get(Compute)
    wanted = ModelFilter(
        text=text,
        kinds=kind or (),
        uses=use or (),
        licences=licence or (),
        publishers=publisher or (),
        origins=origin or (),
        min_parameters=min_parameters,
        max_parameters=max_parameters,
    )
    rows: list[ModelRow] = []
    blocked = 0
    for entry, reason in service.all_models(project_id=project_id):
        if not matches(entry, wanted):
            continue
        answer = runs_here(entry, compute)
        if runs_on_this_computer and answer.result not in (RunsHere.YES, RunsHere.PERHAPS):
            continue
        if reason is not None:
            blocked += 1
            if not include_blocked:
                continue
        rows.append(_row(entry, reason, answer))
    return ModelList(items=rows, released_on=service.installed.released_on, blocked_count=blocked)


@router.get("/facets")
def get_facets() -> FacetsOut:
    """Return the values that the filters and the rules offer."""
    found = facets(entry for entry, _ in _service().all_models())
    return FacetsOut(
        licences=list(found.licences),
        publishers=list(found.publishers),
        origins=list(found.origins),
    )


@router.get("/models/{model_id}")
def get_model(
    model_id: str, project_id: str | None = None, line_id: str | None = None
) -> ModelDetails:
    """Return every fact about one model, and what the licence gate says for each purpose."""
    service = _service()
    entry = service.get_model(model_id)
    decisions = [
        service.preview_check(entry.id, purpose, project_id=project_id, line_id=line_id)
        for purpose in Purpose
    ]
    return ModelDetails(
        id=entry.id,
        name=entry.name,
        kind=entry.kind,
        use=entry.use,
        provider=entry.provider,
        publisher=_fact(entry.publisher),
        origin_country=_fact(entry.origin_country),
        parameters=_fact(entry.parameters),
        active_parameters=_fact(entry.active_parameters),
        context_length=_fact(entry.context_length),
        max_output_tokens=_fact(entry.max_output_tokens),
        download_bytes=_fact(entry.download_bytes),
        gpu_need=_fact(entry.gpu_need),
        trained_on_restricted_output=_fact(entry.trained_on_restricted_output),
        retires_on=_fact(entry.retires_on),
        terms=[_licence(item) for item in terms_of(entry)],
        further_terms=[_licence(item) for item in entry.further_terms],
        repository=entry.repository,
        revision=entry.revision,
        aliases=list(entry.aliases),
        chain=[
            StepOut(
                model_id=step.model_id,
                model_name=step.model_name,
                weights_licence=_licence(step.weights_licence) if step.weights_licence else None,
                code_licence=_licence(step.code_licence) if step.code_licence else None,
            )
            for step in service.licence_chain(entry.id)
        ],
        runs_here=_runs_here(runs_here(entry, registry.get(Compute))),
        decisions=[_decision(item) for item in decisions],
        approvals=[_approval(item) for item in service.approvals.list(entry.id)],
        sample_data=entry.sample_data,
    )


@router.post("/check")
def check(body: CheckIn) -> DecisionOut:
    """Ask the licence gate about one purpose. Nothing is noted, because nothing is used yet."""
    return _decision(
        _service().preview_check(
            body.model_id, body.purpose, project_id=body.project_id, line_id=body.line_id
        )
    )


@router.post("/models/{model_id}/conditions/{condition_id}/confirm", status_code=204)
def confirm_condition(model_id: str, condition_id: str) -> None:
    """Confirm that a condition of the licence is met, such as a revenue limit."""
    _service().confirm_condition(model_id, condition_id)


# --- rules -----------------------------------------------------------------


@router.get("/rules")
def list_rules() -> list[RuleOut]:
    """Return every rule, and the ones that came with the app and were lifted."""
    service = _service()
    return [
        *(_rule(rule) for rule in service.rules()),
        *(_rule(rule, lifted=True) for rule in service.lifted_defaults()),
    ]


@router.post("/rules/preview")
def preview_rule(body: RuleIn) -> RuleChangeOut:
    """Say which model lines a rule would affect, without saving it."""
    service = _service()
    return _change(service.preview_rule(_draft(service, body)))


@router.post("/rules", status_code=201)
def add_rule(body: RuleIn) -> RuleChangeOut:
    """Save a rule. It counts at once for every new use of a model."""
    service = _service()
    return _change(service.add_rule(_draft(service, body)))


@router.delete("/rules/{rule_id}")
def remove_rule(rule_id: str) -> RuleChangeOut:
    """Remove a rule, or lift one that came with the app."""
    return _change(_service().remove_rule(rule_id))


@router.post("/rules/{rule_id}/restore")
def restore_rule(rule_id: str) -> RuleChangeOut:
    """Bring back a rule that came with the app and was lifted."""
    return _change(_service().restore_default(rule_id))


# --- approvals -------------------------------------------------------------


@router.get("/approvals")
def list_approvals(model_id: str | None = None) -> list[ApprovalOut]:
    """Return the legal approvals, the newest first, with those that have ended."""
    return [_approval(item) for item in _service().approvals.list(model_id)]


@router.post("/approvals/statement")
def approval_statement(body: ApprovalIn) -> Statement:
    """Return the sentence that the person has to confirm before `/approvals` accepts it."""
    service = _service()
    new = _new_approval(body)
    service.approvals.check(new)
    return Statement(text=confirmation_statement(service.get_model(new.model_id), new))


@router.post("/approvals", status_code=201)
def attach_approval(body: ApprovalIn) -> ApprovalOut:
    """Attach a legal approval. The app keeps the document and does not judge its content."""
    return _approval(_service().approvals.attach(_new_approval(body)))


@router.post("/approvals/{approval_id}/revoke")
def revoke_approval(approval_id: str, body: Reason) -> ApprovalOut:
    """End an approval now. The model is locked again at once."""
    return _approval(_service().approvals.revoke(approval_id, body.reason))


# --- turning records into answers ------------------------------------------


def _row(entry: ModelEntry, reason: str | None, answer: Answer) -> ModelRow:
    terms = terms_of(entry)
    return ModelRow(
        id=entry.id,
        name=entry.name,
        kind=entry.kind,
        use=entry.use,
        provider=entry.provider,
        publisher=entry.publisher.value,
        origin_country=entry.origin_country.value,
        parameters=entry.parameters.value,
        context_length=entry.context_length.value,
        download_bytes=entry.download_bytes.value,
        licence=terms[0].name if terms else None,
        licence_class=terms[0].licence_class if terms else LicenceClass.UNKNOWN,
        blocked_because=reason,
        runs_here=_runs_here(answer),
        sample_data=entry.sample_data,
    )


def _runs_here(answer: Answer) -> RunsHereOut:
    return RunsHereOut(result=answer.result, reason=answer.reason, needed_bytes=answer.needed_bytes)


def _fact(fact: Fact[Any]) -> FactOut[Any]:
    return FactOut(
        value=fact.value, source_url=fact.source_url, read_on=fact.read_on, note=fact.note
    )


def _conditions(items: Sequence[Any]) -> list[ConditionOut]:
    return [ConditionOut(id=x.id, text=x.text, source_url=x.source_url) for x in items]


def _licence(licence: Licence) -> LicenceOut:
    return LicenceOut(
        name=licence.name,
        licence_class=licence.licence_class,
        version=licence.version,
        url=licence.url,
        read_on=licence.read_on,
        summary=licence.summary,
        conditions=_conditions(licence.conditions),
    )


def _decision(decision: LicenceDecision) -> DecisionOut:
    return DecisionOut(
        allowed=decision.allowed,
        code=decision.code,
        model_id=decision.model_id,
        purpose=decision.purpose,
        reason=decision.reason,
        next_step=decision.next_step,
        terms_name=decision.terms_name,
        terms_version=decision.terms_version,
        terms_url=decision.terms_url,
        terms_read_on=decision.terms_read_on,
        approval_id=decision.approval_id,
        approved_by=decision.approved_by,
        approval_ends_on=decision.approval_ends_on,
        unconfirmed_conditions=_conditions(decision.unconfirmed_conditions),
        warnings=list(decision.warnings),
        note=NOT_LEGAL_ADVICE,
    )


def _draft(service: CatalogueService, body: RuleIn) -> Rule:
    return service.draft_rule(
        body.effect, body.field, body.value, body.reason, body.scope.to_scope()
    )


def _rule(rule: Rule, *, lifted: bool = False) -> RuleOut:
    return RuleOut(
        id=rule.id,
        effect=rule.effect,
        field=rule.field,
        value=rule.value,
        reason=rule.reason,
        scope_kind=rule.scope.kind,
        scope_id=rule.scope.id,
        created_at=rule.created_at,
        built_in=rule.built_in,
        lifted=lifted,
    )


def _change(change: RuleChange) -> RuleChangeOut:
    return RuleChangeOut(
        rule=_rule(change.rule),
        affected=[
            AffectedLineOut(
                line_id=line.line_id,
                line_name=line.line_name,
                model_id=line.model_id,
                purpose=line.purpose,
                before=line.before,
                after=line.after,
            )
            for line in change.affected
        ],
    )


def _new_approval(body: ApprovalIn) -> NewApproval:
    try:
        document = base64.b64decode(body.document_base64, validate=True)
    except (binascii.Error, ValueError):
        raise ApprovalError("The document did not arrive in one piece.") from None
    return NewApproval(
        model_id=body.model_id,
        scope=body.scope.to_scope(),
        document_name=body.document_name,
        document=document,
        approved_by=body.approved_by,
        confirmed_by=body.confirmed_by,
        starts_on=body.starts_on,
        ends_on=body.ends_on,
        confirmed_statement=body.confirmed_statement,
    )


def _approval(approval: Approval) -> ApprovalOut:
    return ApprovalOut(
        id=approval.id,
        model_id=approval.model_id,
        scope_kind=approval.scope.kind,
        scope_id=approval.scope.id,
        document_name=approval.document_name,
        document_digest=approval.document_digest,
        document_bytes=approval.document_bytes,
        approved_by=approval.approved_by,
        confirmed_by=approval.confirmed_by,
        starts_on=approval.starts_on,
        ends_on=approval.ends_on,
        terms_name=approval.terms_name,
        terms_version=approval.terms_version,
        created_at=approval.created_at,
        revoked_at=approval.revoked_at,
        revoked_reason=approval.revoked_reason,
    )


ModelDetails.model_rebuild()
