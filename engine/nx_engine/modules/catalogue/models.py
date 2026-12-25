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


_BASE_MODELS = {"info": {"projects": "shared: about base models, which everybody may see"}}


class ListRow(Base):
    """A list of models that this workspace took: from the app, from a file or from an address."""

    __tablename__ = "catalogue_lists"
    __table_args__ = _BASE_MODELS

    id: Mapped[str] = mapped_column(primary_key=True)
    released_on: Mapped[date]
    edition: Mapped[int]
    source: Mapped[str]
    key_id: Mapped[str | None]
    models: Mapped[str]
    """JSON: the terms of each model after this list was taken, see `updates.terms.to_json`."""

    taken_at: Mapped[datetime]
    taken_by: Mapped[str]


class ChangeRow(Base):
    """Something that a list says differently from the one before."""

    __tablename__ = "catalogue_changes"
    __table_args__ = _BASE_MODELS

    id: Mapped[str] = mapped_column(primary_key=True)
    list_id: Mapped[str] = mapped_column(index=True)
    kind: Mapped[str]
    model_ids: Mapped[str]
    """JSON: the IDs of the models with this same change."""

    before: Mapped[str]
    after: Mapped[str]
    direction: Mapped[str]
    is_warning: Mapped[bool]
    takes_back: Mapped[str | None]
    found_at: Mapped[datetime]


class ChangeItemRow(Base):
    """A model line, a dataset or a route that a change is about, with the decision about it."""

    __tablename__ = "catalogue_change_items"

    id: Mapped[str] = mapped_column(primary_key=True)
    change_id: Mapped[str] = mapped_column(index=True)
    kind: Mapped[str]
    subject_id: Mapped[str]
    subject_name: Mapped[str]
    line_id: Mapped[str | None] = mapped_column(index=True)
    project_id: Mapped[str | None] = mapped_column(index=True)
    model_id: Mapped[str]
    purpose: Mapped[str]
    terms_version: Mapped[str | None]
    before_code: Mapped[str | None]
    after_code: Mapped[str | None]
    last_used_at: Mapped[datetime | None]
    state: Mapped[str] = mapped_column(index=True)
    decided_by: Mapped[str | None]
    decided_at: Mapped[datetime | None]
    reason: Mapped[str | None]
    replacement_id: Mapped[str | None]


class UpdateAddressRow(Base):
    """Where the app looks for a newer list. There is one at most."""

    __tablename__ = "catalogue_update_address"
    __table_args__ = _BASE_MODELS

    id: Mapped[str] = mapped_column(primary_key=True)
    url: Mapped[str]
    looked_at: Mapped[datetime | None]
    problem: Mapped[str | None]


class RetestRow(Base):
    """A test of new base models for a model line."""

    __tablename__ = "catalogue_retests"

    id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str] = mapped_column(index=True)
    project_id: Mapped[str] = mapped_column(index=True)
    state: Mapped[str] = mapped_column(index=True)
    created_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]
    body: Mapped[str]
    """JSON: `retests.records.Retest`."""


class RetestScheduleRow(Base):
    """When the app looks for new base models for a model line."""

    __tablename__ = "catalogue_retest_schedules"

    line_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    next_at: Mapped[datetime | None] = mapped_column(index=True)
    body: Mapped[str]
    """JSON: `retests.records.RetestSchedule`."""
