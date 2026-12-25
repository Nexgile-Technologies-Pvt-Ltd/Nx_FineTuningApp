"""The licence gate. Plain functions without storage, so that every rule is easy to test.

The order matters: an unknown model first, then the rules of the user, then the terms.
Whatever the gate cannot find out counts as "no" (NFR-7).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from itertools import groupby

from nx_engine.contracts.catalogue import (
    DecisionCode,
    Licence,
    LicenceClass,
    LicenceCondition,
    LicenceDecision,
    ModelEntry,
    ModelKind,
    Purpose,
)
from nx_engine.modules.catalogue.records import (
    Approval,
    Confirmation,
    Rule,
    RuleEffect,
    RuleField,
    Scope,
    ScopeKind,
)

SHAPES_TRAINING_DATA = frozenset({Purpose.TEACHER, Purpose.JUDGE_SHAPING})

_STRICTNESS = {
    LicenceClass.PERMISSIVE: 0,
    LicenceClass.CONDITIONAL: 1,
    LicenceClass.RESTRICTED: 2,
    LicenceClass.UNKNOWN: 3,
}
_AS = {
    Purpose.BASE: "as a base model",
    Purpose.TEACHER: "as a teacher",
    Purpose.JUDGE_SHAPING: "as a judge that shapes training data",
    Purpose.JUDGE_REPORTING: "to report scores and answers",
}


@dataclass(frozen=True, slots=True, kw_only=True)
class Situation:
    """Everything the gate looks at, besides the model."""

    now: datetime
    rules: Sequence[Rule] = ()
    confirmations: Sequence[Confirmation] = ()
    approvals: Sequence[Approval] = ()
    project_id: str | None = None
    business_unit: str | None = None
    line_id: str | None = None
    has_permit: bool = False
    """The job started before a rule blocked the model, so the rules no longer stop it."""

    terms_from: Mapping[str, str] = field(default_factory=dict)
    """The base model of each version of our own. The version has the terms of its base, so a
    condition that somebody confirmed there is not asked again for each version."""

    names: Mapping[str, str] = field(default_factory=dict)
    """Names of projects by ID, for the explanation."""


def terms_of(entry: ModelEntry) -> tuple[Licence, ...]:
    """Every licence that applies to one entry, the strictest first."""
    if entry.weights_licence is None:
        return ()
    all_terms = [entry.weights_licence, *entry.further_terms]
    if entry.code_licence is not None:
        all_terms.append(entry.code_licence)
    return tuple(sorted(all_terms, key=lambda licence: -_STRICTNESS[licence.licence_class]))


def refuse_unknown(name: str, purpose: Purpose, now: datetime, hint: str = "") -> LicenceDecision:
    return LicenceDecision(
        allowed=False,
        code=DecisionCode.UNKNOWN_MODEL,
        model_id=name,
        purpose=purpose,
        reason=(
            f"The model “{name}” is not in the catalogue, so nobody has checked its terms. {hint}"
        ).strip(),
        next_step="State the real model by its name in the catalogue, or import it first.",
        checked_at=now,
    )


def decide(chain: Sequence[ModelEntry], purpose: Purpose, situation: Situation) -> LicenceDecision:
    """Answer for a model. `chain` starts with it and goes down to its first base model."""
    subject = chain[0]
    if not situation.has_permit:
        for entry in chain:
            refusal = _stopped_by_rule(subject, entry, purpose, situation)
            if refusal is not None:
                return refusal
    if purpose is Purpose.BASE and subject.kind is ModelKind.HOSTED:
        return _answer(
            subject,
            subject,
            purpose,
            situation,
            code=DecisionCode.NO_WEIGHTS,
            reason=f"{subject.name} runs only at its provider, so it cannot be tuned or served "
            "here.",
            next_step="Pick a model with open weights.",
        )
    approval: Approval | None = None
    for entry in chain:
        verdict = _check_terms(subject, entry, purpose, situation)
        if isinstance(verdict, LicenceDecision):
            return verdict
        approval = approval or verdict
    return _answer(
        subject,
        subject,
        purpose,
        situation,
        code=DecisionCode.ALLOWED,
        reason=(
            f"{subject.name} may be used {_AS[purpose]}, because of the approval by "
            f"{approval.approved_by} until {approval.ends_on.isoformat()}."
            if approval
            else f"The terms allow {subject.name} {_AS[purpose]}."
        ),
        approval=approval,
        warnings=_warnings(chain, purpose, approval),
    )


# --- rules -----------------------------------------------------------------


def _stopped_by_rule(
    subject: ModelEntry, entry: ModelEntry, purpose: Purpose, situation: Situation
) -> LicenceDecision | None:
    rules = [rule for rule in situation.rules if _applies(rule.scope, situation)]
    built_on = "" if entry is subject else f"{subject.name} is built on {entry.name}. "

    def refuse(reason: str) -> LicenceDecision:
        return _answer(
            subject,
            entry,
            purpose,
            situation,
            code=DecisionCode.BLOCKED_BY_RULE,
            reason=built_on + reason,
            next_step="Pick another model, or change the rule in the catalogue.",
        )

    for rule in rules:
        if rule.effect is RuleEffect.BLOCK:
            values = _values(entry, rule.field)
            if None in values:
                return refuse(
                    f"The {rule.field} of {entry.name} is unknown, and a rule for "
                    f"{_where(rule.scope, situation)} blocks by {rule.field}."
                )
            if rule.value.casefold() in values:
                return refuse(
                    f"A rule for {_where(rule.scope, situation)} blocks {entry.name}: {rule.reason}"
                )

    allows = [rule for rule in rules if rule.effect is RuleEffect.ALLOW]
    allows.sort(key=lambda rule: (rule.scope.kind, rule.scope.id or "", rule.field))
    for (scope, rule_field), group in groupby(allows, key=lambda rule: (rule.scope, rule.field)):
        wanted = [rule.value for rule in group]
        if not {value.casefold() for value in wanted} & _values(entry, rule_field):
            return refuse(
                f"{_where(scope, situation).capitalize()} allows only this {rule_field}: "
                f"{', '.join(sorted(wanted))}. {entry.name} does not match."
            )
    return None


def _applies(scope: Scope, situation: Situation) -> bool:
    """A call that names no project gets the rules of every project: stricter, never looser."""
    if scope.kind is ScopeKind.WORKSPACE or situation.project_id is None:
        return True
    if scope.kind is ScopeKind.BUSINESS_UNIT:
        unit = situation.business_unit
        return unit is None or unit.casefold() == (scope.id or "").casefold()
    return scope.id == situation.project_id


def _values(entry: ModelEntry, rule_field: RuleField) -> set[str | None]:
    values: Iterable[str | None]
    match rule_field:
        case RuleField.MODEL:
            values = [entry.id]
        case RuleField.LICENCE:
            values = [licence.name for licence in terms_of(entry)] or [None]
        case RuleField.PUBLISHER:
            values = [entry.publisher.value]
        case RuleField.ORIGIN:
            values = [entry.origin_country.value]
    return {None if value is None else value.casefold() for value in values}


def _where(scope: Scope, situation: Situation) -> str:
    match scope.kind:
        case ScopeKind.WORKSPACE:
            return "this workspace"
        case ScopeKind.BUSINESS_UNIT:
            return f"the business unit “{scope.id}”"
        case _:
            return f"the project “{situation.names.get(scope.id or '', scope.id)}”"


# --- terms -----------------------------------------------------------------


def _check_terms(
    subject: ModelEntry, entry: ModelEntry, purpose: Purpose, situation: Situation
) -> LicenceDecision | Approval | None:
    """A refusal, the approval that allows it, or None when the terms simply allow it."""
    built_on = "" if entry is subject else f"{subject.name} is built on {entry.name}. "
    terms = terms_of(entry)
    if not terms or terms[0].licence_class is LicenceClass.UNKNOWN:
        return _answer(
            subject,
            entry,
            purpose,
            situation,
            code=DecisionCode.UNKNOWN_TERMS,
            reason=f"{built_on}The terms of {entry.name} are unknown, and unknown means no.",
            next_step="Pick a model with known terms, or have its licence checked and import it.",
        )
    owner_of_terms = situation.terms_from.get(entry.id, entry.id)
    confirmed = {
        (item.condition_id, item.licence_version)
        for item in situation.confirmations
        if item.model_id == owner_of_terms
    }
    open_conditions = tuple(
        condition
        for licence in terms
        for condition in licence.conditions
        if (condition.id, licence.version) not in confirmed
    )
    if open_conditions:
        return _answer(
            subject,
            entry,
            purpose,
            situation,
            code=DecisionCode.CONDITION_NOT_CONFIRMED,
            reason=f"{built_on}The licence of {entry.name} has a condition: "
            f"{open_conditions[0].text}",
            next_step="Read the licence. If the condition is met, confirm it in the catalogue.",
            conditions=open_conditions,
        )
    if any(
        licence.licence_class is LicenceClass.CONDITIONAL and not licence.conditions
        for licence in terms
    ):
        return _answer(
            subject,
            entry,
            purpose,
            situation,
            code=DecisionCode.UNKNOWN_TERMS,
            reason=f"{built_on}The licence of {entry.name} has a condition that the catalogue "
            "does not name.",
            next_step="Pick another model.",
        )
    if purpose not in SHAPES_TRAINING_DATA or terms[0].licence_class is not LicenceClass.RESTRICTED:
        return None
    return _find_approval(subject, entry, purpose, situation, built_on)


def _find_approval(
    subject: ModelEntry, entry: ModelEntry, purpose: Purpose, situation: Situation, built_on: str
) -> LicenceDecision | Approval:
    today = situation.now.date()
    here = [
        approval
        for approval in situation.approvals
        if approval.model_id == entry.id and _covers(approval.scope, situation)
    ]
    for approval in here:
        if approval.counts_on(today):
            return approval
    terms = terms_of(entry)[0]
    ended = [a for a in here if a.revoked_at is not None or a.ends_on < today]
    if ended:
        last = max(ended, key=lambda approval: approval.ends_on)
        how = (
            f"was taken back on {last.revoked_at.date().isoformat()}"
            if last.revoked_at
            else f"ended on {last.ends_on.isoformat()}"
        )
        return _answer(
            subject,
            entry,
            purpose,
            situation,
            code=DecisionCode.APPROVAL_ENDED,
            reason=f"{built_on}The approval for {entry.name} by {last.approved_by} {how}. "
            f"{terms.summary}",
            next_step="Attach a new legal approval, or pick an open teacher.",
        )
    elsewhere = any(
        approval.model_id == entry.id and approval.counts_on(today)
        for approval in situation.approvals
    )
    return _answer(
        subject,
        entry,
        purpose,
        situation,
        code=DecisionCode.APPROVAL_NEEDED,
        reason=f"{built_on}{entry.name} cannot be used {_AS[purpose]}. {terms.summary}"
        + (" There is an approval, but not for this model line." if elsewhere else ""),
        next_step="Attach a legal approval, or pick an open teacher.",
    )


def _covers(scope: Scope, situation: Situation) -> bool:
    """An approval has to name the place of the call. Without a place, only a general one counts."""
    match scope.kind:
        case ScopeKind.WORKSPACE:
            return True
        case ScopeKind.BUSINESS_UNIT:
            unit = situation.business_unit
            return unit is not None and unit.casefold() == (scope.id or "").casefold()
        case ScopeKind.PROJECT:
            return scope.id == situation.project_id
        case ScopeKind.LINE:
            return scope.id == situation.line_id


# --- the answer ------------------------------------------------------------


def _warnings(
    chain: Sequence[ModelEntry], purpose: Purpose, approval: Approval | None
) -> tuple[str, ...]:
    warnings: list[str] = []
    for entry in chain:
        if purpose in SHAPES_TRAINING_DATA and entry.trained_on_restricted_output.value:
            note = entry.trained_on_restricted_output.note or ""
            warnings.append(
                f"{entry.name} learned from the output of a restricted model. {note}".strip()
            )
        if approval is not None and approval.model_id == entry.id:
            current = terms_of(entry)[0]
            if (approval.terms_name, approval.terms_version) != (current.name, current.version):
                warnings.append(
                    f"The approval was given on {approval.created_at.date().isoformat()} for the "
                    f"terms “{approval.terms_version}”. They are now “{current.version}”."
                )
    return tuple(warnings)


def _answer(
    subject: ModelEntry,
    decisive: ModelEntry,
    purpose: Purpose,
    situation: Situation,
    *,
    code: DecisionCode,
    reason: str,
    next_step: str = "",
    approval: Approval | None = None,
    conditions: tuple[LicenceCondition, ...] = (),
    warnings: tuple[str, ...] = (),
) -> LicenceDecision:
    terms = terms_of(decisive)
    strictest = terms[0] if terms else None
    return LicenceDecision(
        allowed=code is DecisionCode.ALLOWED,
        code=code,
        model_id=subject.id,
        purpose=purpose,
        reason=reason,
        next_step=next_step,
        provider=subject.provider or subject.publisher.value,
        terms_name=strictest.name if strictest else None,
        terms_version=strictest.version if strictest else None,
        terms_url=strictest.url if strictest else None,
        terms_read_on=strictest.read_on if strictest else None,
        approval_id=approval.id if approval else None,
        approved_by=approval.approved_by if approval else None,
        approval_ends_on=approval.ends_on if approval else None,
        unconfirmed_conditions=conditions,
        warnings=warnings,
        checked_at=situation.now,
    )
