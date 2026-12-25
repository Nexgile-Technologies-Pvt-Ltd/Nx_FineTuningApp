"""What the catalogue keeps: rules, confirmed conditions, approvals and uses."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum

from nx_engine.contracts.catalogue import DecisionCode, Purpose


class RuleEffect(StrEnum):
    ALLOW = "allow"
    """Only models that match may be used, as far as this field goes."""

    BLOCK = "block"
    """Matching models may not be used. A block always wins over an allow."""


class RuleField(StrEnum):
    MODEL = "model"
    LICENCE = "licence"
    PUBLISHER = "publisher"
    ORIGIN = "origin"


class ScopeKind(StrEnum):
    WORKSPACE = "workspace"
    BUSINESS_UNIT = "business_unit"
    PROJECT = "project"
    LINE = "line"
    """Only for approvals."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Scope:
    kind: ScopeKind
    id: str | None = None
    """The project, the line or the name of the business unit. None for the workspace."""

    def __post_init__(self) -> None:
        if (self.kind is ScopeKind.WORKSPACE) != (self.id is None):
            raise ValueError("Every scope except the whole workspace names what it covers.")

    @classmethod
    def workspace(cls) -> Scope:
        return cls(kind=ScopeKind.WORKSPACE)

    @classmethod
    def business_unit(cls, name: str) -> Scope:
        return cls(kind=ScopeKind.BUSINESS_UNIT, id=name)

    @classmethod
    def project(cls, project_id: str) -> Scope:
        return cls(kind=ScopeKind.PROJECT, id=project_id)

    @classmethod
    def line(cls, line_id: str) -> Scope:
        return cls(kind=ScopeKind.LINE, id=line_id)


@dataclass(frozen=True, slots=True, kw_only=True)
class Rule:
    id: str
    effect: RuleEffect
    field: RuleField
    value: str
    reason: str
    scope: Scope
    created_at: datetime | None = None
    created_by: str | None = None
    built_in: bool = False
    """Came with the app, such as the block on Mistral Medium 3.5. The user can lift it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Confirmation:
    """The user said that a condition of a licence is met. A new licence version asks again."""

    model_id: str
    condition_id: str
    licence_version: str
    confirmed_by: str
    confirmed_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class Approval:
    """A legal approval that unlocks a restricted model for training on its output."""

    id: str
    model_id: str
    scope: Scope
    document_name: str
    document_digest: str
    document_bytes: int
    approved_by: str
    """The person who gave the approval, for example the counsel."""

    confirmed_by: str
    """The person who attached the document and confirmed what it says."""

    starts_on: date
    ends_on: date
    """The last day on which it counts, in UTC."""

    terms_name: str
    terms_version: str
    """The version of the terms when the approval was attached."""

    created_at: datetime
    revoked_at: datetime | None = None
    revoked_reason: str | None = None

    def counts_on(self, day: date) -> bool:
        return self.revoked_at is None and self.starts_on <= day <= self.ends_on


@dataclass(frozen=True, slots=True, kw_only=True)
class Permit:
    """A job that was allowed to use a model may finish, even when a rule blocks it later."""

    job_id: str
    model_id: str
    purpose: Purpose
    given_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class Use:
    """A model line that used a model. It is how the app knows which lines a change affects."""

    line_id: str
    project_id: str | None
    model_id: str
    purpose: Purpose
    last_used_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class AffectedLine:
    line_id: str
    line_name: str
    model_id: str
    purpose: Purpose
    before: DecisionCode
    after: DecisionCode


@dataclass(frozen=True, slots=True, kw_only=True)
class RuleChange:
    """The result of a changed rule, or of a preview of it."""

    rule: Rule
    affected: tuple[AffectedLine, ...]
