"""The tables of the ``registry`` module. No other module reads them."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from nx_engine.core import db


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with ``registry_``."""

    metadata = db.metadata_for("registry")
    type_annotation_map = db.TYPES


class LineRow(Base):
    """One row for each model line. Every change of a line locks it first, so that two
    changes at once run one after the other, on PostgreSQL too."""

    __tablename__ = "registry_lines"

    line_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    last_number: Mapped[int] = mapped_column(default=0)


class VersionRow(Base):
    __tablename__ = "registry_versions"
    __table_args__ = (
        UniqueConstraint("line_id", "number"),
        # The database itself refuses a second live or canary version of a line.
        Index(
            "uq_registry_versions_live",
            "line_id",
            unique=True,
            sqlite_where=text("status = 'live'"),
            postgresql_where=text("status = 'live'"),
        ),
        Index(
            "uq_registry_versions_canary",
            "line_id",
            unique=True,
            sqlite_where=text("status = 'canary'"),
            postgresql_where=text("status = 'canary'"),
        ),
        CheckConstraint("traffic_percent BETWEEN 0 AND 100", name="traffic_percent"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str] = mapped_column(ForeignKey("registry_lines.line_id"), index=True)
    project_id: Mapped[str] = mapped_column(index=True)
    number: Mapped[int]
    run_id: Mapped[str] = mapped_column(unique=True)
    content_digest: Mapped[str]
    origin: Mapped[str]
    base_model_id: Mapped[str] = mapped_column(index=True)
    base_name: Mapped[str]
    base_revision: Mapped[str]
    base_digest: Mapped[str]
    base_licence: Mapped[str]
    method: Mapped[str]
    owner_name: Mapped[str]
    status: Mapped[str]
    traffic_percent: Mapped[int] = mapped_column(default=0)
    revision: Mapped[int] = mapped_column(default=1)
    registered_at: Mapped[datetime]
    status_changed_at: Mapped[datetime]
    trained_at: Mapped[datetime | None]
    parent_version_id: Mapped[str | None] = mapped_column(index=True)
    settings: Mapped[dict[str, Any]] = mapped_column(JSON)
    teachers: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    precision: Mapped[str | None]
    note: Mapped[str | None]
    health: Mapped[str]
    health_reason: Mapped[str | None]
    held_since: Mapped[datetime | None]
    """Set while the version may not answer real users, whatever its release says."""
    held_reason: Mapped[str | None]
    held_by_kind: Mapped[str | None]
    held_by_name: Mapped[str | None]
    held_by_id: Mapped[str | None]

    files: Mapped[list[FileRow]] = relationship(
        order_by="FileRow.position", cascade="all, delete-orphan", lazy="selectin"
    )
    datasets: Mapped[list[DatasetLinkRow]] = relationship(
        order_by="DatasetLinkRow.position", cascade="all, delete-orphan", lazy="selectin"
    )
    scores: Mapped[list[ScoreRow]] = relationship(
        order_by="ScoreRow.id", cascade="all, delete-orphan", lazy="selectin"
    )


class FileRow(Base):
    __tablename__ = "registry_files"

    version_id: Mapped[str] = mapped_column(ForeignKey("registry_versions.id"), primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    digest: Mapped[str] = mapped_column(index=True)
    size_bytes: Mapped[int]
    role: Mapped[str]


class DatasetLinkRow(Base):
    __tablename__ = "registry_version_datasets"

    version_id: Mapped[str] = mapped_column(ForeignKey("registry_versions.id"), primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    dataset_version_id: Mapped[str] = mapped_column(index=True)
    digest: Mapped[str]
    role: Mapped[str]


class ScoreRow(Base):
    __tablename__ = "registry_scores"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    version_id: Mapped[str] = mapped_column(ForeignKey("registry_versions.id"), index=True)
    evaluation_id: Mapped[str] = mapped_column(index=True)
    test_set_version_id: Mapped[str]
    against: Mapped[str]
    slice_name: Mapped[str | None]
    value: Mapped[float]
    low: Mapped[float]
    high: Mapped[float]
    cases: Mapped[int]
    measured_at: Mapped[datetime]


class StatusChangeRow(Base):
    """The history of each version. Rows are only ever added."""

    __tablename__ = "registry_status_changes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    version_id: Mapped[str] = mapped_column(ForeignKey("registry_versions.id"), index=True)
    line_id: Mapped[str] = mapped_column(index=True)
    before: Mapped[str]
    after: Mapped[str]
    traffic_before: Mapped[int]
    traffic_after: Mapped[int]
    actor_kind: Mapped[str]
    actor_name: Mapped[str]
    actor_id: Mapped[str] = mapped_column(default="", server_default="")
    reason: Mapped[str]
    at: Mapped[datetime]


class KeyRow(Base):
    """The public part of each key. The private part is only in the secret store."""

    __tablename__ = "registry_keys"

    id: Mapped[str] = mapped_column(primary_key=True)
    public_key: Mapped[str]
    label: Mapped[str]
    is_own: Mapped[bool]
    state: Mapped[str]
    created_at: Mapped[datetime]
    decided_at: Mapped[datetime | None]
    decided_by: Mapped[str | None]


class SignatureRow(Base):
    """A signature of this workspace. The newest one of a version counts."""

    __tablename__ = "registry_signatures"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    version_id: Mapped[str] = mapped_column(ForeignKey("registry_versions.id"), index=True)
    key_id: Mapped[str] = mapped_column(ForeignKey("registry_keys.id"))
    source_key_id: Mapped[str | None]
    signed_by: Mapped[str]
    statement: Mapped[str]
    signature: Mapped[str]
    reason: Mapped[str]
    signed_at: Mapped[datetime]


class StatementRow(Base):
    """The signature that came with an import, kept as it was."""

    __tablename__ = "registry_received_statements"

    version_id: Mapped[str] = mapped_column(ForeignKey("registry_versions.id"), primary_key=True)
    key_id: Mapped[str] = mapped_column(ForeignKey("registry_keys.id"), index=True)
    statement: Mapped[str]
    signature: Mapped[str]


class DatasetIndexRow(Base):
    """A dataset version whose links were read. Its content is fixed, so once is enough."""

    __tablename__ = "registry_dataset_index"

    dataset_version_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    name: Mapped[str]
    number: Mapped[int]
    digest: Mapped[str]
    row_count: Mapped[int]
    rows_without_source: Mapped[int]
    teachers: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    indexed_at: Mapped[datetime]


class DatasetPartRow(Base):
    """A folder, document or passage that went into a dataset version. The name is kept
    here, so that the trace can be read after the source was deleted."""

    __tablename__ = "registry_dataset_parts"
    __table_args__ = (Index("ix_registry_dataset_parts_id", "id", "kind"),)

    dataset_version_id: Mapped[str] = mapped_column(
        ForeignKey("registry_dataset_index.dataset_version_id"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(primary_key=True)
    id: Mapped[str] = mapped_column(primary_key=True)
    label: Mapped[str]
    object_version: Mapped[str | None]
    digest: Mapped[str | None]
    parent_id: Mapped[str | None]
    """The document of a passage, or the folder of a document."""
    row_count: Mapped[int]


class LinkCheckRow(Base):
    """The results of the daily check. The newest one counts."""

    __tablename__ = "registry_link_checks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    checked_at: Mapped[datetime]
    versions: Mapped[int]
    datasets: Mapped[int]
    documents: Mapped[int]
    gaps: Mapped[list[dict[str, Any]]] = mapped_column(JSON)


class GateRow(Base):
    """One question to a person, with what they see."""

    __tablename__ = "registry_gates"
    __table_args__ = (
        # The same question can be open only once.
        Index(
            "uq_registry_gates_open",
            "subject_key",
            unique=True,
            sqlite_where=text("state = 'open'"),
            postgresql_where=text("state = 'open'"),
        ),
        Index("ix_registry_gates_opened", "opened_at", "id"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    subject_key: Mapped[str]
    """Stands for the kind, the project, the line and the subjects without their versions."""
    kind: Mapped[str]
    project_id: Mapped[str] = mapped_column(index=True)
    state: Mapped[str] = mapped_column(index=True)
    request: Mapped[dict[str, Any]] = mapped_column(JSON)
    digest: Mapped[str]
    opened_by_kind: Mapped[str]
    opened_by_name: Mapped[str]
    opened_by_id: Mapped[str] = mapped_column(default="", server_default="")
    opened_at: Mapped[datetime]
    changed_at: Mapped[datetime]


class DecisionRow(Base):
    """One answer, with an exact copy of what the person saw. Only the end is added later."""

    __tablename__ = "registry_decisions"

    id: Mapped[str] = mapped_column(primary_key=True)
    gate_id: Mapped[str] = mapped_column(ForeignKey("registry_gates.id"), unique=True)
    subject_key: Mapped[str] = mapped_column(index=True)
    request: Mapped[dict[str, Any]] = mapped_column(JSON)
    digest: Mapped[str]
    is_approved: Mapped[bool]
    reason: Mapped[str]
    requested_by_kind: Mapped[str]
    requested_by_name: Mapped[str]
    requested_by_id: Mapped[str] = mapped_column(default="", server_default="")
    decided_by_kind: Mapped[str]
    decided_by_name: Mapped[str]
    decided_by_id: Mapped[str] = mapped_column(default="", server_default="")
    decided_at: Mapped[datetime]
    approver_name: Mapped[str | None]
    override_ends_at: Mapped[datetime | None]
    is_automatic: Mapped[bool]
    ended_at: Mapped[datetime | None]
    ended_by: Mapped[str | None]
    end_reason: Mapped[str | None]
    made_by: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    """Who built what it is about. None for a decision from before the app kept it."""
    approvals: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)


class ApprovalRow(Base):
    """One person said yes. A gate that needs two people stays open after the first."""

    __tablename__ = "registry_approvals"
    __table_args__ = (Index("ix_registry_approvals_gate", "gate_id", "at"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    gate_id: Mapped[str] = mapped_column(ForeignKey("registry_gates.id"))
    digest: Mapped[str]
    """What the person saw. The approval counts for nothing else."""
    by_kind: Mapped[str]
    by_name: Mapped[str]
    by_id: Mapped[str]
    at: Mapped[datetime]
    reason: Mapped[str]
    approver_name: Mapped[str | None]
    override_ends_at: Mapped[datetime | None]
    named_by: Mapped[str] = mapped_column(default="", server_default="")
    """Who let this person stand in for an approver. Empty for an approver."""


class StandInRow(Base):
    """Somebody who may decide at the gates of a project while an approver is away."""

    __tablename__ = "registry_stand_ins"
    __table_args__ = (Index("ix_registry_stand_ins_project", "project_id", "until"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    person_id: Mapped[str]
    person_name: Mapped[str]
    until: Mapped[datetime]
    reason: Mapped[str]
    named_by_kind: Mapped[str]
    named_by_name: Mapped[str]
    named_by_id: Mapped[str]
    named_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]
    ended_by: Mapped[str | None]


class TicketToolRow(Base):
    """The ticket tool in which people of a project also decide. Its password is in the secret
    store."""

    __tablename__ = "registry_ticket_tools"

    project_id: Mapped[str] = mapped_column(primary_key=True)
    kind: Mapped[str]
    url: Mapped[str]
    account: Mapped[str]
    place: Mapped[str]
    ticket_type: Mapped[str]
    approved_status: Mapped[str]
    refused_status: Mapped[str]
    assignment_group: Mapped[str]
    gates: Mapped[list[str]] = mapped_column(JSON)
    """The kinds of gates that get a ticket."""
    changed_by: Mapped[str]
    changed_at: Mapped[datetime]
    worked_at: Mapped[datetime | None]
    problem: Mapped[str | None]
    next_step: Mapped[str | None]
    failed_since: Mapped[datetime | None]
    tries: Mapped[int]
    next_try_at: Mapped[datetime | None]


class TicketRow(Base):
    """One ticket, about one gate and exactly the evidence that the gate had."""

    __tablename__ = "registry_tickets"
    __table_args__ = (Index("ix_registry_tickets_open", "project_id", "state"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    gate_id: Mapped[str] = mapped_column(ForeignKey("registry_gates.id"), index=True)
    project_id: Mapped[str]
    digest: Mapped[str]
    tool: Mapped[str]
    state: Mapped[str]
    added_at: Mapped[datetime]
    asked_at: Mapped[datetime | None]
    """When the app first asked the tool to make it. With no ``key`` beside it, the answer got
    lost, and the ticket may exist."""
    ticket_id: Mapped[str | None]
    key: Mapped[str | None]
    url: Mapped[str | None]
    status: Mapped[str | None]
    read_at: Mapped[datetime | None]
    note: Mapped[str | None]
    """What a person has to know, for example why an answer does not count."""


class TicketAccountRow(Base):
    """Which user of the app an account in the ticket tool belongs to."""

    __tablename__ = "registry_ticket_accounts"

    project_id: Mapped[str] = mapped_column(primary_key=True)
    account_id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    person_id: Mapped[str | None]
    person_name: Mapped[str | None]
    matched_by: Mapped[str | None]
    """The admin who said so. None when both have the same mail."""
    seen_at: Mapped[datetime]


class DecisionSubjectRow(Base):
    """What each decision was about, to find the decisions about one object."""

    __tablename__ = "registry_decision_subjects"

    decision_id: Mapped[str] = mapped_column(ForeignKey("registry_decisions.id"), primary_key=True)
    type: Mapped[str] = mapped_column(primary_key=True)
    id: Mapped[str] = mapped_column(primary_key=True, index=True)


class GateSettingRow(Base):
    """A gate that somebody turned off, or on again. No row means that it is on."""

    __tablename__ = "registry_gate_settings"

    project_id: Mapped[str] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(primary_key=True)
    is_on: Mapped[bool]
    approvals_needed: Mapped[int] = mapped_column(default=1, server_default="1")
    reason: Mapped[str]
    changed_by_kind: Mapped[str]
    changed_by_name: Mapped[str]
    changed_by_id: Mapped[str] = mapped_column(default="", server_default="")
    changed_at: Mapped[datetime]


class ExportRow(Base):
    """An export that was made. Its files stay for some days, the record stays."""

    __tablename__ = "registry_exports"

    id: Mapped[str] = mapped_column(primary_key=True)
    version_id: Mapped[str] = mapped_column(ForeignKey("registry_versions.id"), index=True)
    file_name: Mapped[str]
    size_bytes: Mapped[int]
    contents: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    """The path, digest, size and place of each file, in the order in which it is sent."""
    made_by: Mapped[str]
    made_at: Mapped[datetime]


class PackRow(Base):
    """The evidence pack of a release. It is stored in the same step as the decision, and
    neither of them ever changes."""

    __tablename__ = "registry_evidence_packs"

    id: Mapped[str] = mapped_column(primary_key=True)
    decision_id: Mapped[str] = mapped_column(ForeignKey("registry_decisions.id"), unique=True)
    version_id: Mapped[str] = mapped_column(ForeignKey("registry_versions.id"), index=True)
    file_name: Mapped[str]
    digest: Mapped[str]
    size_bytes: Mapped[int]
    key_id: Mapped[str]
    missing: Mapped[list[str]] = mapped_column(JSON)
    """The parts of the evidence that are not in it."""
    made_at: Mapped[datetime]


class ChartRow(Base):
    """A chart that a person attached. It goes into the next evidence pack of the version."""

    __tablename__ = "registry_charts"

    id: Mapped[str] = mapped_column(primary_key=True)
    version_id: Mapped[str] = mapped_column(ForeignKey("registry_versions.id"), index=True)
    chart_id: Mapped[str]
    title: Mapped[str]
    finding: Mapped[str]
    picture_digest: Mapped[str]
    table_csv: Mapped[str]
    attached_by: Mapped[str]
    attached_at: Mapped[datetime]


class CardTextRow(Base):
    """What a person wrote on the card of a model version or of a dataset version. Everything
    else on a card is read when somebody looks at it."""

    __tablename__ = "registry_card_texts"

    kind: Mapped[str] = mapped_column(primary_key=True)
    subject_id: Mapped[str] = mapped_column(primary_key=True)
    purpose: Mapped[str | None]
    limits: Mapped[str | None]
    owner: Mapped[str | None]
    risk_class: Mapped[str | None]
    changed_by: Mapped[str]
    changed_at: Mapped[datetime]


class CardCopyRow(Base):
    """The cards as they were at a release. Stored in the same step as the decision, and
    never changed."""

    __tablename__ = "registry_card_copies"

    decision_id: Mapped[str] = mapped_column(ForeignKey("registry_decisions.id"), primary_key=True)
    version_id: Mapped[str] = mapped_column(ForeignKey("registry_versions.id"), index=True)
    content: Mapped[dict[str, Any]] = mapped_column(JSON)
    made_at: Mapped[datetime]


class CardTemplateRow(Base):
    """A document of the customer with places for the fields of a card."""

    __tablename__ = "registry_card_templates"

    id: Mapped[str] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(index=True)
    name: Mapped[str]
    file_name: Mapped[str]
    format: Mapped[str]
    digest: Mapped[str]
    matches: Mapped[dict[str, Any]] = mapped_column(JSON)
    """Each place of the document, and the key of the field that goes there, or None."""
    changed_by: Mapped[str]
    changed_at: Mapped[datetime]
