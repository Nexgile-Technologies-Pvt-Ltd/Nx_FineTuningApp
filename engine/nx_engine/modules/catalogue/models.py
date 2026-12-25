"""Tables of `catalogue`. No other module may import this file."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `catalogue_`."""

    metadata = db.metadata_for("catalogue")
    type_annotation_map = db.TYPES


class RuleRow(Base):
    __tablename__ = "catalogue_rules"

    id: Mapped[str] = mapped_column(primary_key=True)
    effect: Mapped[str]
    field: Mapped[str]
    value: Mapped[str]
    reason: Mapped[str]
    scope_kind: Mapped[str]
    scope_id: Mapped[str | None]
    created_at: Mapped[datetime]
    created_by: Mapped[str]


class LiftedDefaultRow(Base):
    """A rule that came with the app and that the user has lifted."""

    __tablename__ = "catalogue_lifted_defaults"

    rule_id: Mapped[str] = mapped_column(primary_key=True)
    lifted_at: Mapped[datetime]


class ConfirmationRow(Base):
    __tablename__ = "catalogue_confirmations"

    model_id: Mapped[str] = mapped_column(primary_key=True)
    condition_id: Mapped[str] = mapped_column(primary_key=True)
    licence_version: Mapped[str] = mapped_column(primary_key=True)
    confirmed_by: Mapped[str]
    confirmed_at: Mapped[datetime]


class ApprovalRow(Base):
    __tablename__ = "catalogue_approvals"

    id: Mapped[str] = mapped_column(primary_key=True)
    model_id: Mapped[str] = mapped_column(index=True)
    scope_kind: Mapped[str]
    scope_id: Mapped[str | None]
    document_name: Mapped[str]
    document_digest: Mapped[str]
    document_bytes: Mapped[int]
    approved_by: Mapped[str]
    confirmed_by: Mapped[str]
    starts_on: Mapped[date]
    ends_on: Mapped[date]
    terms_name: Mapped[str]
    terms_version: Mapped[str]
    created_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]
    revoked_reason: Mapped[str | None]


class PermitRow(Base):
    """A job that was allowed to use a model, so that a later rule does not stop it."""

    __tablename__ = "catalogue_permits"

    job_id: Mapped[str] = mapped_column(primary_key=True)
    model_id: Mapped[str] = mapped_column(primary_key=True)
    purpose: Mapped[str] = mapped_column(primary_key=True)
    given_at: Mapped[datetime]


class UseRow(Base):
    """Which model line used which model, and when it last did."""

    __tablename__ = "catalogue_uses"

    line_id: Mapped[str] = mapped_column(primary_key=True)
    model_id: Mapped[str] = mapped_column(primary_key=True)
    purpose: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str | None] = mapped_column(index=True)
    last_used_at: Mapped[datetime]


class AddressRow(Base):
    """A private server that offers models. Its token is in the operating system's secret store."""

    __tablename__ = "catalogue_addresses"

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    url: Mapped[str]
    created_at: Mapped[datetime]


class ImportedRow(Base):
    """A model that the user imported, with the facts from its own files."""

    __tablename__ = "catalogue_imported"

    model_id: Mapped[str] = mapped_column(primary_key=True)
    revision: Mapped[str]
    record: Mapped[str]
    """JSON, see `weights.look.Record`."""

    files: Mapped[str]
    """JSON: the SHA-256 of each file. It proves that `model.json` was not changed either."""

    imported_at: Mapped[datetime]
    imported_by: Mapped[str]


class TransferRow(Base):
    """How fast a download was, so that the app can say how long the next one takes."""

    __tablename__ = "catalogue_transfers"

    id: Mapped[str] = mapped_column(primary_key=True)
    model_id: Mapped[str]
    received_bytes: Mapped[int]
    seconds: Mapped[float]
    ended_at: Mapped[datetime]
