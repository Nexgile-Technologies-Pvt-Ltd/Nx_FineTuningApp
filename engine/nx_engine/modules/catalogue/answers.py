"""Answers that several files with routes share."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any, cast

from nx_engine.contracts.catalogue import (
    NOT_LEGAL_ADVICE,
    Catalogue,
    DecisionCode,
    Fact,
    Licence,
    LicenceClass,
    LicenceDecision,
    Purpose,
)
from nx_engine.core import registry
from nx_engine.core.types import ContractModel
from nx_engine.modules.catalogue.service import CatalogueService


def the_service() -> CatalogueService:
    """These routes exist only while the real module is enabled, so the real one answers."""
    return cast(CatalogueService, registry.get(Catalogue))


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


def fact_out(fact: Fact[Any]) -> FactOut[Any]:
    return FactOut(
        value=fact.value, source_url=fact.source_url, read_on=fact.read_on, note=fact.note
    )


def conditions_out(items: Sequence[Any]) -> list[ConditionOut]:
    return [ConditionOut(id=x.id, text=x.text, source_url=x.source_url) for x in items]


def licence_out(licence: Licence) -> LicenceOut:
    return LicenceOut(
        name=licence.name,
        licence_class=licence.licence_class,
        version=licence.version,
        url=licence.url,
        read_on=licence.read_on,
        summary=licence.summary,
        conditions=conditions_out(licence.conditions),
    )


def decision_out(decision: LicenceDecision) -> DecisionOut:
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
        unconfirmed_conditions=conditions_out(decision.unconfirmed_conditions),
        warnings=list(decision.warnings),
        note=NOT_LEGAL_ADVICE,
    )
