"""The tables of this module. No other module reads them."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Index
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db
from nx_engine.core.ids import new_id


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with ``sources_``."""

    metadata = db.metadata_for("sources")
    type_annotation_map = {**db.TYPES, dict[str, Any]: JSON}  # noqa: RUF012


class SourceRow(Base):
    """A connected folder, bucket or site, or the uploads of a project."""

    __tablename__ = "sources_source"

    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(index=True)
    name: Mapped[str]
    kind: Mapped[str]
    settings: Mapped[dict[str, Any]]
    """Never holds a password or a token. Those are in ``security.secrets``."""
    rules: Mapped[dict[str, Any]]
    reading: Mapped[dict[str, Any]] = mapped_column(default=dict)
    """The languages for OCR, the limit for low confidence, and similar choices."""
    schedule: Mapped[dict[str, Any]] = mapped_column(default=dict)
    next_sync_at: Mapped[datetime | None]
    sync_job_id: Mapped[str | None]
    """The last sync that was asked for. The schedule waits until it has ended."""
    question: Mapped[dict[str, Any] | None]
    """Something only the user can decide, for example whether half of the files are
    really gone. The next syncs wait for the answer."""
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]
    removed_at: Mapped[datetime | None]
    marker: Mapped[str | None]
    """Where the next ``list_changes`` starts."""
    holding: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default="{}")
    """What counts as unusual here (SRC-10). See ``HoldRules``."""
    sharing: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default="{}")
    """What a person entered about who may see the documents, and how the last look at the
    permissions went (SRC-6). See ``Sharing``."""


class DocumentRow(Base):
    """One file at one place. Its content is shared with others through the digest."""

    __tablename__ = "sources_document"
    __table_args__ = (
        Index(None, "source_id", "path_key"),
        Index(None, "source_id", "item_id"),
        Index(None, "project_id", "state"),
    )

    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    project_id: Mapped[str]
    source_id: Mapped[str]
    archive_id: Mapped[str | None] = mapped_column(index=True)
    """The archive that this file was found in."""
    is_archive: Mapped[bool] = mapped_column(default=False)
    """An archive is remembered to see whether it changed. It is not a document."""
    item_id: Mapped[str]
    path: Mapped[str]
    path_key: Mapped[str]
    folder: Mapped[str]
    name: Mapped[str]
    name_key: Mapped[str]
    """The name in one normal form and without capitals, for searching."""
    media_type: Mapped[str]
    size_bytes: Mapped[int]
    digest: Mapped[str | None] = mapped_column(index=True)
    version: Mapped[int]
    source_version: Mapped[str | None]
    """Changes when the content changes. Compared before anything is read."""
    source_version_label: Mapped[str | None]
    url: Mapped[str | None]
    author: Mapped[str | None]
    created_at: Mapped[datetime | None]
    modified_at: Mapped[datetime | None]
    first_seen_at: Mapped[datetime]
    last_seen_at: Mapped[datetime]
    changed_at: Mapped[datetime]
    state: Mapped[str]
    state_code: Mapped[str | None]
    state_reason: Mapped[str | None]
    state_next_step: Mapped[str | None]
    page_count: Mapped[int | None]
    confidence: Mapped[float | None]
    corrected: Mapped[bool] = mapped_column(default=False)
    read_again: Mapped[dict[str, Any] | None]
    """How a person wants this document to be read, when it is not as its source says."""
    held_version: Mapped[int | None]
    """The version of the file at the source, when it was held back or rejected (SRC-10). It is
    the same as ``version`` when there is no earlier one that can stay in use."""
    access_id: Mapped[str | None] = mapped_column(index=True)
    """Who may see it, as an ``AccessRow`` (SRC-6). ``None`` when nobody knows."""
    access_checked_at: Mapped[datetime | None]
    access_note: Mapped[str | None]
    """Why the source did not say who may see it."""
    access_before_id: Mapped[str | None]
    """Who could see it before somebody lost the access. ``None`` once they all have it again."""
    access_narrowed_at: Mapped[datetime | None]

    @property
    def is_forgotten(self) -> bool:
        """Its name was deleted for good. No item of a source has an empty ID. See
        ``forgotten.py``."""
        return not self.item_id

    @property
    def is_held(self) -> bool:
        return self.held_version is not None and self.held_version == self.version

    @property
    def is_behind(self) -> bool:
        """An earlier version stays in use. The file at the source is another one."""
        return self.held_version is not None and self.held_version != self.version


class VersionRow(Base):
    """The file of a document at one time, with the text that was read from it.

    ``ready_at`` is set when the text may be used for the first time. From then on
    nothing here changes: another text for the same file makes a new version.
    """

    __tablename__ = "sources_version"

    document_id: Mapped[str] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    digest: Mapped[str] = mapped_column(index=True)
    media_type: Mapped[str]
    size_bytes: Mapped[int]
    path: Mapped[str]
    source_version_label: Mapped[str | None]
    modified_at: Mapped[datetime | None]
    changed_by: Mapped[str | None]
    """The ID at the source of who made this version, as far as the source says it."""
    changed_by_name: Mapped[str | None]
    stored_at: Mapped[datetime]
    text_digest: Mapped[str | None]
    """The text with its passages, as one file in the store. See ``reading.py``."""
    read_digest: Mapped[str | None]
    """The same text as the parser read it, before any correction."""
    page_count: Mapped[int | None]
    confidence: Mapped[float | None]
    corrected: Mapped[bool] = mapped_column(default=False)
    corrections_from: Mapped[int | None]
    """An earlier version whose corrections nobody has compared with this text yet."""
    checked_at: Mapped[datetime | None]
    """When a person accepted or corrected this text. No limit can take it out again."""
    doubt: Mapped[str | None]
    """Why a person sent this text back to be checked, until somebody accepts or corrects it."""
    ready_at: Mapped[datetime | None]


class ReadingRow(Base):
    """What a parser made of one file with one set of settings, good or bad.

    Two documents with the same content share it, and a file that was only moved or
    changed back is not read again.
    """

    __tablename__ = "sources_reading"

    digest: Mapped[str] = mapped_column(primary_key=True)
    settings_key: Mapped[str] = mapped_column(primary_key=True)
    parser: Mapped[str]
    text_digest: Mapped[str | None]
    page_count: Mapped[int | None]
    confidence: Mapped[float | None]
    problem: Mapped[dict[str, Any] | None]
    made_at: Mapped[datetime]
    seconds: Mapped[float]


class ReaderServerRow(Base):
    """The server that reads documents, if a person has confirmed one (SRC-11). There is one for
    the workspace, and its address is all that the app keeps."""

    __tablename__ = "sources_reader_server"
    __table_args__ = {  # noqa: RUF012 - SQLAlchemy reads it
        "info": {"projects": "shared: the server that an admin confirmed for everybody"}
    }

    id: Mapped[str] = mapped_column(primary_key=True)
    address: Mapped[str]
    is_inside: Mapped[bool]
    """In the network of the company, and not on the internet."""
    rule_id: Mapped[str]
    """The rule of the network guard that lets the app connect to it."""
    version: Mapped[str]
    confirmed_by: Mapped[str]
    confirmed_at: Mapped[datetime]


class ComparisonRow(Base):
    """The same documents, read by two readers (SRC-11). The texts are in ``ReadingRow``."""

    __tablename__ = "sources_comparison"

    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(index=True)
    readers: Mapped[list[str]] = mapped_column(JSON)
    """The kinds of the two readers, see ``ReaderKind``."""
    documents: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    """The documents with their numbers for each reader, see ``Compared``."""
    state: Mapped[str]
    job_id: Mapped[str | None]
    made_by: Mapped[str]
    made_at: Mapped[datetime]


class DecisionRow(Base):
    """What a person decided about a document (SRC-9)."""

    __tablename__ = "sources_decision"

    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(index=True)
    document_id: Mapped[str] = mapped_column(index=True)
    kind: Mapped[str]
    about: Mapped[str | None]
    """Why the document waited, in the words that the person saw."""
    reason: Mapped[str | None]
    """The words of the person, when they left the document out."""
    settings: Mapped[dict[str, Any] | None]
    """How it was read again."""
    outcome: Mapped[str | None]
    """What came of reading it again."""
    version: Mapped[int]
    new_version: Mapped[int]
    old_text_digest: Mapped[str | None]
    new_text_digest: Mapped[str | None]
    made_by: Mapped[str]
    made_at: Mapped[datetime]


class HeldRow(Base):
    """A new version of a document that was held back, and what a person decided (SRC-10)."""

    __tablename__ = "sources_held"
    __table_args__ = (
        Index(None, "document_id", "version"),
        Index(None, "project_id", "state"),
        Index(None, "source_id", "digest"),
    )

    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    project_id: Mapped[str]
    source_id: Mapped[str]
    sync_id: Mapped[str]
    """The sync that brought it. All that one sync brought is one batch."""
    document_id: Mapped[str]
    version: Mapped[int]
    digest: Mapped[str]
    previous_version: Mapped[int | None]
    """The version that stays in use until somebody has decided."""
    reasons: Mapped[dict[str, Any]]
    """The words for each reason, by its code."""
    changed_by: Mapped[str | None]
    """The ID at the source of who brought this content. It can be an earlier version again."""
    changed_by_name: Mapped[str | None]
    share_left: Mapped[float | None]
    """How much of the text before is still in this version."""
    state: Mapped[str]
    held_at: Mapped[datetime]
    decided_at: Mapped[datetime | None]
    decided_by: Mapped[str | None]
    decision_reason: Mapped[str | None]


class AccessRow(Base):
    """Who may see some documents of a source. Documents with the same access share it."""

    __tablename__ = "sources_access"
    __table_args__ = (Index(None, "source_id", "digest", unique=True),)

    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    project_id: Mapped[str]
    source_id: Mapped[str]
    digest: Mapped[str]
    gates: Mapped[dict[str, Any]]
    """See ``access.py``. It names people and groups by their ``IdentityRow``."""
    by_hand: Mapped[bool] = mapped_column(default=False)
    made_at: Mapped[datetime]


class IdentityRow(Base):
    """A person or a group that a source names, and who that is at the login of the company."""

    __tablename__ = "sources_identity"
    __table_args__ = (Index(None, "source_id", "kind", "key", unique=True),)

    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    project_id: Mapped[str]
    source_id: Mapped[str]
    kind: Mapped[str]
    key: Mapped[str]
    name: Mapped[str]
    mail: Mapped[str | None]
    login_id: Mapped[str | None]
    members: Mapped[dict[str, Any] | None]
    """For a group: the addresses of its members, and how many have none."""
    gone_at: Mapped[datetime | None]
    seen_at: Mapped[datetime]
    matched_login: Mapped[str | None]
    matched_by: Mapped[str | None]
    """Who said who this is. With it, ``matched_login`` counts, also when it is empty."""
    matched_at: Mapped[datetime | None]


class ProjectRow(Base):
    """What a person chose for all documents of a project."""

    __tablename__ = "sources_project"

    project_id: Mapped[str] = mapped_column(primary_key=True)
    confidence_limit: Mapped[float]
    updated_at: Mapped[datetime]


class UploadRow(Base):
    """A file that arrived from the screen and waits for the rest of its batch."""

    __tablename__ = "sources_upload"

    batch_id: Mapped[str] = mapped_column(primary_key=True)
    path_key: Mapped[str] = mapped_column(primary_key=True)
    source_id: Mapped[str]
    path: Mapped[str]
    digest: Mapped[str]
    size_bytes: Mapped[int]
    modified_at: Mapped[datetime | None]
    uploaded_at: Mapped[datetime]


class ForgottenRow(Base):
    """How a sync knows a file again whose name was deleted. See ``forgotten.py``."""

    __tablename__ = "sources_forgotten"

    document_id: Mapped[str] = mapped_column(primary_key=True)
    digest: Mapped[str] = mapped_column(primary_key=True)
    """Of its place at the source, or of a content that it had."""
    project_id: Mapped[str] = mapped_column(index=True)
    source_id: Mapped[str]


class PreviewRow(Base):
    """The last look at a source: what a sync would bring in (SRC-4)."""

    __tablename__ = "sources_preview"

    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    source_id: Mapped[str] = mapped_column(index=True)
    job_id: Mapped[str | None]
    state: Mapped[str]
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    found: Mapped[int]
    listing_digest: Mapped[str | None]
    """Path, size and problem of each file, as one file in the store."""
    sample: Mapped[dict[str, Any]]
    """The paths of the PDF files that were opened, and whether each is a scan."""
    reasons: Mapped[dict[str, Any]]
    """The words for each code in the list."""
    error: Mapped[str | None]
    error_next_step: Mapped[str | None]


class SyncRow(Base):
    """One run of a sync, with its report."""

    __tablename__ = "sources_sync"

    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    source_id: Mapped[str] = mapped_column(index=True)
    project_id: Mapped[str]
    trigger: Mapped[str]
    state: Mapped[str]
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    counts: Mapped[dict[str, Any]]
    activity: Mapped[dict[str, Any] | None]
    """How much this sync brought, beside what is normal here. See ``Watch.activity``."""
    error: Mapped[str | None]
    error_next_step: Mapped[str | None]


class SyncEntryRow(Base):
    """One line of a report: what happened to one file. Unchanged files have none."""

    __tablename__ = "sources_sync_entry"
    __table_args__ = (Index(None, "sync_id", "kind", "code"),)

    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    sync_id: Mapped[str]
    document_id: Mapped[str | None]
    kind: Mapped[str]
    path: Mapped[str]
    previous_path: Mapped[str | None]
    code: Mapped[str | None]
    message: Mapped[str | None]
    next_step: Mapped[str | None]
