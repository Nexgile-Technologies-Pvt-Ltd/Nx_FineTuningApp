"""Reads and writes the tables of the catalogue. It holds no rules of its own."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from nx_engine.contracts.catalogue import Purpose
from nx_engine.modules.catalogue.models import (
    ApprovalRow,
    ConfirmationRow,
    LiftedDefaultRow,
    PermitRow,
    RuleRow,
    UseRow,
)
from nx_engine.modules.catalogue.records import (
    Approval,
    Confirmation,
    Permit,
    Rule,
    RuleEffect,
    RuleField,
    Scope,
    ScopeKind,
    Use,
)

type OpenSession = Callable[[], AbstractContextManager[Session]]
"""Opens a transaction. It is saved at the end, and rolled back after an error."""


class CatalogueStore:
    def __init__(self, session: OpenSession, read_session: OpenSession) -> None:
        self.begin = session
        self._read = read_session

    # --- reading -----------------------------------------------------------

    def rules(self) -> Sequence[Rule]:
        with self._read() as session:
            rows = session.scalars(select(RuleRow).order_by(RuleRow.id)).all()
            return [
                Rule(
                    id=row.id,
                    effect=RuleEffect(row.effect),
                    field=RuleField(row.field),
                    value=row.value,
                    reason=row.reason,
                    scope=_scope(row),
                    created_at=row.created_at,
                    created_by=row.created_by,
                )
                for row in rows
            ]

    def lifted_defaults(self) -> frozenset[str]:
        with self._read() as session:
            return frozenset(session.scalars(select(LiftedDefaultRow.rule_id)))

    def confirmations(self) -> Sequence[Confirmation]:
        with self._read() as session:
            return [
                Confirmation(
                    model_id=row.model_id,
                    condition_id=row.condition_id,
                    licence_version=row.licence_version,
                    confirmed_by=row.confirmed_by,
                    confirmed_at=row.confirmed_at,
                )
                for row in session.scalars(select(ConfirmationRow))
            ]

    def approvals(self) -> Sequence[Approval]:
        with self._read() as session:
            return [
                Approval(
                    id=row.id,
                    model_id=row.model_id,
                    scope=_scope(row),
                    document_name=row.document_name,
                    document_digest=row.document_digest,
                    document_bytes=row.document_bytes,
                    approved_by=row.approved_by,
                    confirmed_by=row.confirmed_by,
                    starts_on=row.starts_on,
                    ends_on=row.ends_on,
                    terms_name=row.terms_name,
                    terms_version=row.terms_version,
                    created_at=row.created_at,
                    revoked_at=row.revoked_at,
                    revoked_reason=row.revoked_reason,
                )
                for row in session.scalars(select(ApprovalRow).order_by(ApprovalRow.id))
            ]

    def permit(self, job_id: str, model_id: str, purpose: Purpose) -> Permit | None:
        with self._read() as session:
            row = session.get(PermitRow, (job_id, model_id, purpose.value))
            if row is None:
                return None
            return Permit(job_id=job_id, model_id=model_id, purpose=purpose, given_at=row.given_at)

    def uses(self) -> Sequence[Use]:
        with self._read() as session:
            return [
                Use(
                    line_id=row.line_id,
                    project_id=row.project_id,
                    model_id=row.model_id,
                    purpose=Purpose(row.purpose),
                    last_used_at=row.last_used_at,
                )
                for row in session.scalars(select(UseRow).order_by(UseRow.line_id))
            ]


# --- writing: each one runs inside a transaction of the service ----------------


def add_rule(session: Session, rule: Rule) -> None:
    assert rule.created_at is not None and rule.created_by is not None
    session.add(
        RuleRow(
            id=rule.id,
            effect=rule.effect.value,
            field=rule.field.value,
            value=rule.value,
            reason=rule.reason,
            scope_kind=rule.scope.kind.value,
            scope_id=rule.scope.id,
            created_at=rule.created_at,
            created_by=rule.created_by,
        )
    )


def remove_rule(session: Session, rule_id: str) -> None:
    session.execute(delete(RuleRow).where(RuleRow.id == rule_id))


def lift_default(session: Session, rule_id: str, at: datetime) -> None:
    session.merge(LiftedDefaultRow(rule_id=rule_id, lifted_at=at))


def restore_default(session: Session, rule_id: str) -> None:
    session.execute(delete(LiftedDefaultRow).where(LiftedDefaultRow.rule_id == rule_id))


def add_confirmation(session: Session, item: Confirmation) -> None:
    session.merge(
        ConfirmationRow(
            model_id=item.model_id,
            condition_id=item.condition_id,
            licence_version=item.licence_version,
            confirmed_by=item.confirmed_by,
            confirmed_at=item.confirmed_at,
        )
    )


def add_approval(session: Session, item: Approval) -> None:
    session.add(
        ApprovalRow(
            id=item.id,
            model_id=item.model_id,
            scope_kind=item.scope.kind.value,
            scope_id=item.scope.id,
            document_name=item.document_name,
            document_digest=item.document_digest,
            document_bytes=item.document_bytes,
            approved_by=item.approved_by,
            confirmed_by=item.confirmed_by,
            starts_on=item.starts_on,
            ends_on=item.ends_on,
            terms_name=item.terms_name,
            terms_version=item.terms_version,
            created_at=item.created_at,
        )
    )


def revoke_approval(session: Session, approval_id: str, at: datetime, reason: str) -> None:
    row = session.get_one(ApprovalRow, approval_id)
    row.revoked_at = at
    row.revoked_reason = reason


def add_permit(session: Session, permit: Permit) -> None:
    session.merge(
        PermitRow(
            job_id=permit.job_id,
            model_id=permit.model_id,
            purpose=permit.purpose.value,
            given_at=permit.given_at,
        )
    )


def record_use(session: Session, use: Use) -> None:
    session.merge(
        UseRow(
            line_id=use.line_id,
            model_id=use.model_id,
            purpose=use.purpose.value,
            project_id=use.project_id,
            last_used_at=use.last_used_at,
        )
    )


def _scope(row: RuleRow | ApprovalRow) -> Scope:
    return Scope(kind=ScopeKind(row.scope_kind), id=row.scope_id)
