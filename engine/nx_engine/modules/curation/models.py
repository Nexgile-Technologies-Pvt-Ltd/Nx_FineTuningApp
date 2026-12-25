"""Tables of `curation`. No other module may import this file.

No table holds a found value. Finds are stored as positions in the original text.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `curation_`."""

    metadata = db.metadata_for("curation")
    type_annotation_map = db.TYPES


class PrivacyRulesRow(Base):
    """One version of the privacy rules of a project. Rows never change."""

    __tablename__ = "curation_privacy_rules"
    __table_args__ = (sa.UniqueConstraint("project_id", "number"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    #: Counts up from 1. The highest number holds.
    number: Mapped[int]
    #: Digest over the rules, see `PrivacyRules.version`.
    version: Mapped[str]
    rules: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    created_at: Mapped[datetime]


class ScreeningRow(Base):
    """What the rules found in one version of one document."""

    __tablename__ = "curation_screenings"
    __table_args__ = (
        sa.UniqueConstraint("document_id", "document_version", "rules_version"),
        sa.Index(None, "project_id", "current", "status"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    document_id: Mapped[str]
    document_version: Mapped[int]
    rules_version: Mapped[str]
    #: The newest result for this document. Older ones stay for older chunk sets.
    current: Mapped[bool] = mapped_column(default=True)
    #: `nothing_found`, `redacted`, `held` or `released`.
    status: Mapped[str]
    #: `release` or `hold`, when a person decided about this result.
    decision: Mapped[str | None]
    #: Why the document waits or waited: types, or `unsupported_language`.
    hold_reasons: Mapped[list[str]] = mapped_column(sa.JSON)
    #: `[start, end, type, rule]` for each find, in the original text.
    findings: Mapped[list[list[Any]]] = mapped_column(sa.JSON)
    #: Finds by type, in the text and in the file name.
    counts: Mapped[dict[str, int]] = mapped_column(sa.JSON)
    languages: Mapped[list[str]] = mapped_column(sa.JSON)
    unchecked_languages: Mapped[list[str]] = mapped_column(sa.JSON)
    created_at: Mapped[datetime]


class PrivacyDecisionRow(Base):
    """A person released a document or held it back. The newest one counts."""

    __tablename__ = "curation_privacy_decisions"
    __table_args__ = (sa.Index(None, "document_id"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    document_id: Mapped[str]
    document_version: Mapped[int]
    #: `release` or `hold`.
    decision: Mapped[str]
    #: The reasons that the person saw. A new reason needs a new decision.
    hold_reasons: Mapped[list[str]] = mapped_column(sa.JSON)
    created_at: Mapped[datetime]


class SampleRow(Base):
    """A part of a document in which a person marks every value by hand."""

    __tablename__ = "curation_samples"
    __table_args__ = (sa.Index(None, "project_id"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    document_id: Mapped[str]
    document_version: Mapped[int]
    #: The part of the original text to mark.
    start: Mapped[int]
    end: Mapped[int]
    language: Mapped[str]
    #: `[start, end, type]` for each mark, in the original text.
    marks: Mapped[list[list[Any]]] = mapped_column(sa.JSON, default=list)
    #: Set when the person said that every value is marked. Only then it counts.
    finished_at: Mapped[datetime | None]
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]


class MeasurementRow(Base):
    """How much the rules missed on the marked sample."""

    __tablename__ = "curation_measurements"
    __table_args__ = (sa.Index(None, "project_id"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    rules_version: Mapped[str]
    report: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    created_at: Mapped[datetime]


class SettingsRow(Base):
    """What a user chose for one step of a project, such as the limit for low confidence."""

    __tablename__ = "curation_settings"

    project_id: Mapped[str] = mapped_column(primary_key=True)
    #: `classification`, `duplicates` or `chunks`.
    step: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    updated_at: Mapped[datetime]


class CategoryRow(Base):
    """A category that documents can belong to."""

    __tablename__ = "curation_categories"
    __table_args__ = (sa.Index(None, "project_id"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    name: Mapped[str]
    #: What belongs here. The model reads it.
    description: Mapped[str]
    created_at: Mapped[datetime]
    #: Set when it was merged, split or removed. The row stays for older chunk sets.
    ended_at: Mapped[datetime | None]
    merged_into: Mapped[str | None]


class FolderRuleRow(Base):
    """Every document in this folder, and below it, belongs to a category."""

    __tablename__ = "curation_folder_rules"
    __table_args__ = (sa.UniqueConstraint("project_id", "folder"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    #: With `/` between the parts. Empty means every folder.
    folder: Mapped[str]
    category_id: Mapped[str]
    created_at: Mapped[datetime]


class AssignmentRow(Base):
    """The category of one document, or why it waits for a person."""

    __tablename__ = "curation_assignments"
    __table_args__ = (
        sa.UniqueConstraint("document_id"),
        sa.Index(None, "project_id", "present", "status"),
        sa.Index(None, "project_id", "category_id"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    document_id: Mapped[str]
    document_version: Mapped[int]
    #: False while the document is not ready at its source. A decision by hand is kept.
    present: Mapped[bool]
    #: `assigned` or `review`. Only assigned documents go on.
    status: Mapped[str]
    category_id: Mapped[str | None]
    #: Who decided: `hand`, `folder` or `model`. Empty while it waits.
    decided_by: Mapped[str | None]
    #: Why it waits, see `ReviewReason`.
    review_reason: Mapped[str | None]

    # What the model said. It stays here when a person decides something else.
    first_category_id: Mapped[str | None]
    confidence: Mapped[float | None]
    second_category_id: Mapped[str | None]
    second_confidence: Mapped[float | None]
    reason: Mapped[str | None]
    #: The passage that decided it, as a place in the original text.
    evidence_start: Mapped[int | None]
    evidence_end: Mapped[int | None]
    model_id: Mapped[str | None]
    model_version: Mapped[str | None]
    #: Digest over everything that went into the answer. Equal means: do not ask again.
    asked_with: Mapped[str | None]
    updated_at: Mapped[datetime]


class LabelRow(Base):
    """A document that a person sorts without seeing the answer of the app."""

    __tablename__ = "curation_labels"
    __table_args__ = (sa.UniqueConstraint("document_id"), sa.Index(None, "project_id"))

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    document_id: Mapped[str]
    #: Empty until the person has decided.
    category_id: Mapped[str | None]
    created_at: Mapped[datetime]
    labelled_at: Mapped[datetime | None]


class FingerprintRow(Base):
    """What is kept of a document to compare it with others. It holds no text."""

    __tablename__ = "curation_fingerprints"
    __table_args__ = (sa.Index(None, "project_id"),)

    document_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    document_version: Mapped[int]
    word_count: Mapped[int]
    #: The main language, or nothing when it is not known.
    language: Mapped[str | None]
    text_digest: Mapped[str]
    numbers_digest: Mapped[str]
    negations_digest: Mapped[str]
    #: 128 numbers with 32 bits, see `copies/fingerprint.py`.
    signature: Mapped[bytes] = mapped_column(sa.LargeBinary)


class VectorRow(Base):
    """The meaning of a document as numbers. Making it takes long, so it is kept."""

    __tablename__ = "curation_vectors"
    __table_args__ = (sa.Index(None, "project_id"),)

    document_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    #: Digest of the text that it stands for, and the model that made it.
    text_digest: Mapped[str]
    model: Mapped[str]
    #: Numbers with 16 bits, with a length of 1 together.
    data: Mapped[bytes] = mapped_column(sa.LargeBinary)


class DuplicatePairRow(Base):
    """Two documents that are alike enough to be shown at some limit."""

    __tablename__ = "curation_duplicate_pairs"
    __table_args__ = (sa.Index(None, "project_id"),)

    #: The smaller ID first.
    one_id: Mapped[str] = mapped_column(primary_key=True)
    two_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    same_text: Mapped[bool]
    #: Share of common word groups.
    overlap: Mapped[float | None]
    #: Likeness of the meaning.
    meaning: Mapped[float | None]


class DuplicateClusterRow(Base):
    """Documents that hang together at the limits of the project."""

    __tablename__ = "curation_duplicate_clusters"
    __table_args__ = (sa.Index(None, "project_id", "number"),)

    #: A group keeps its ID as long as most of its documents stay together.
    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    #: What a person sees: "Group 12".
    number: Mapped[int]
    kept_document_id: Mapped[str]
    kept_because: Mapped[str]
    #: The two documents that are least alike, and how much.
    weakest_one_id: Mapped[str]
    weakest_two_id: Mapped[str]
    weakest_likeness: Mapped[float]
    #: Whether that number is about the `text` or the `meaning`.
    weakest_scale: Mapped[str]
    member_count: Mapped[int]
    suggested_count: Mapped[int]
    look_count: Mapped[int]
    removed_count: Mapped[int]


class DuplicateMemberRow(Base):
    """One document of a group, compared with the one to keep."""

    __tablename__ = "curation_duplicate_members"
    __table_args__ = (sa.Index(None, "cluster_id"), sa.Index(None, "project_id", "state"))

    document_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    cluster_id: Mapped[str]
    #: `keep`, `suggested`, `look`, `kept_by_hand` or `removed`.
    state: Mapped[str]
    #: Why a person has to look, see `LookReason`.
    look_because: Mapped[str | None]
    same_text: Mapped[bool]
    overlap: Mapped[float | None]
    meaning: Mapped[float | None]


class DuplicateKeepRow(Base):
    """A person decided that this document stays, although it is in a group."""

    __tablename__ = "curation_duplicate_keeps"
    __table_args__ = (sa.Index(None, "project_id"),)

    document_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    created_at: Mapped[datetime]


class RemovalRow(Base):
    """A copy that a person removed. The document itself is never touched."""

    __tablename__ = "curation_duplicate_removals"
    __table_args__ = (
        sa.Index(None, "project_id", "undone_at"),
        sa.Index(None, "batch_id"),
        sa.Index(None, "document_id"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    #: Everything that was removed with one click.
    batch_id: Mapped[str]
    cluster_id: Mapped[str]
    document_id: Mapped[str]
    kept_document_id: Mapped[str]
    created_at: Mapped[datetime]
    #: Empty while the removal holds.
    undone_at: Mapped[datetime | None]


class TemplatePartRow(Base):
    """A paragraph that stands in many documents, such as the text of a form."""

    __tablename__ = "curation_template_parts"
    __table_args__ = (sa.UniqueConstraint("project_id", "digest"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    digest: Mapped[str]
    #: Redacted.
    text: Mapped[str]
    #: How many documents had it in the last run. 0 for a text that a person typed.
    document_count: Mapped[int]
    #: Leave it out when documents are compared.
    ignored: Mapped[bool]


class TemplateUseRow(Base):
    """A document that had this paragraph in the last run, so that the text can go with the last one."""

    __tablename__ = "curation_template_uses"
    __table_args__ = (sa.Index(None, "project_id"), sa.Index(None, "document_id"))

    template_id: Mapped[str] = mapped_column(primary_key=True)
    document_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]


class ChunkSetRow(Base):
    """All chunks of a project that were cut with the same settings."""

    __tablename__ = "curation_chunk_sets"
    __table_args__ = (sa.UniqueConstraint("project_id", "settings_version"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    #: Counts up from 1 in a project, to have a name for a person.
    number: Mapped[int]
    settings: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    settings_version: Mapped[str]
    created_at: Mapped[datetime]
    #: The end of the last run that came to an end. The newest one is the set in use.
    finished_at: Mapped[datetime | None]
    #: How many chunks have each size in tokens, `[[size, count], ...]`, after that run.
    sizes: Mapped[list[list[int]]] = mapped_column(sa.JSON, default=list)


class CutRow(Base):
    """One version of one document, cut into chunks. Its chunks never change."""

    __tablename__ = "curation_cuts"
    __table_args__ = (
        sa.Index(None, "chunk_set_id", "current", "document_id"),
        sa.Index(None, "document_id"),
    )

    #: Made from everything that the chunks depend on. The same input gives the same ID.
    id: Mapped[str] = mapped_column(primary_key=True)
    chunk_set_id: Mapped[str]
    project_id: Mapped[str]
    document_id: Mapped[str]
    document_version: Mapped[int]
    #: Redacted.
    document_name: Mapped[str]
    redaction_version: Mapped[str]
    category_id: Mapped[str]
    category_name: Mapped[str]
    #: The newest cut of this document in this set. Older ones stay for older datasets.
    current: Mapped[bool]
    #: The user asked for headings, and the document has none.
    no_headings: Mapped[bool]
    #: The chunks in use, after the changes by hand.
    chunk_count: Mapped[int]
    #: How many changes by hand are in it.
    edit_count: Mapped[int] = mapped_column(default=0, server_default=sa.text("0"))
    created_at: Mapped[datetime]


class ChunkRow(Base):
    """A passage for training. Its text is redacted.

    Its text and place never change. A change by hand makes new rows, and says in `in_use`
    which ones count, see `by_hand/`.
    """

    __tablename__ = "curation_chunks"
    __table_args__ = (sa.Index(None, "cut_id", "ordinal", "part"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    cut_id: Mapped[str]
    ordinal: Mapped[int]
    #: The order of parts with the same number, after a person split it.
    part: Mapped[int] = mapped_column(default=0, server_default=sa.text("0"))
    in_use: Mapped[bool] = mapped_column(default=True, server_default=sa.true())
    text: Mapped[str]
    #: The place in the original text of this document version.
    start: Mapped[int]
    end: Mapped[int]
    first_page: Mapped[int | None]
    last_page: Mapped[int | None]
    token_count: Mapped[int]
    #: Redacted.
    heading_path: Mapped[list[str]] = mapped_column(sa.JSON)
    kind: Mapped[str]
    repeated_chars: Mapped[int]
    language: Mapped[str | None]
    redactions: Mapped[dict[str, int]] = mapped_column(sa.JSON)
    #: The flags `redaction_harms_text` and `personal_data_not_checked`.
    harmed: Mapped[bool]
    unchecked: Mapped[bool]

    # Only for a chunk that a person made.
    #: The last change that made it.
    edit_id: Mapped[str | None]
    #: The chunks of the app that it was made from.
    origins: Mapped[list[str] | None] = mapped_column(sa.JSON(none_as_null=True))
    #: `[start, end, first_page, last_page]` for each passage, when it has several.
    places: Mapped[list[list[int | None]] | None] = mapped_column(sa.JSON(none_as_null=True))
    #: It has words that are not in the chunks of the app.
    added: Mapped[bool] = mapped_column(default=False, server_default=sa.false())


class ChunkEditRow(Base):
    """A person split, joined, changed or dropped chunks of a document.

    It is made again each time the document is cut, or shown as a conflict when its
    passage is not there any more.
    """

    __tablename__ = "curation_chunk_edits"
    __table_args__ = (sa.Index(None, "project_id", "state"), sa.Index(None, "document_id"))

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    document_id: Mapped[str]
    document_version: Mapped[int]
    #: `split`, `join`, `change` or `drop`.
    kind: Mapped[str]
    #: The IDs of the chunks that it replaces, in their order.
    before: Mapped[list[str]] = mapped_column(sa.JSON)
    #: The texts that a person cut or typed, without what repeats the chunk before. Redacted.
    after: Mapped[list[str]] = mapped_column(sa.JSON)
    #: `applied`, `conflict` or `undone`.
    state: Mapped[str]
    made_by: Mapped[str]
    made_at: Mapped[datetime]
    ended_by: Mapped[str | None]
    ended_at: Mapped[datetime | None]


class PairCheckRow(Base):
    """A person looked again at a pair whose passage was changed by hand, and it is still right."""

    __tablename__ = "curation_pair_checks"
    __table_args__ = (sa.Index(None, "project_id"),)

    row_id: Mapped[str] = mapped_column(primary_key=True)
    #: Another text of the pair needs another look.
    content_digest: Mapped[str] = mapped_column(primary_key=True)
    chunk_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    checked_by: Mapped[str]
    checked_at: Mapped[datetime]


class VersionFactsRow(Base):
    """What a document says about itself: from when, where, and which version it is."""

    __tablename__ = "curation_version_facts"
    __table_args__ = (
        sa.Index(None, "project_id", "name_digest"),
        sa.Index(None, "project_id", "title_digest"),
    )

    document_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    #: What was read. When one of these three is different now, it is read again.
    document_version: Mapped[int]
    redaction_version: Mapped[str]
    reader: Mapped[int]
    #: Documents with the same digest are versions of one document, see `versions/reading.py`.
    name_digest: Mapped[str | None]
    title_digest: Mapped[str | None]
    text_digest: Mapped[str]
    effective_from: Mapped[date | None]
    #: `missing`, `several` or `unclear`, when there is no date.
    date_problem: Mapped[str | None]
    #: The words of the document, redacted: the cue and the date, and nothing else.
    date_quotes: Mapped[list[str]] = mapped_column(sa.JSON)
    version: Mapped[str | None]
    version_quote: Mapped[str | None]
    regions: Mapped[list[str]] = mapped_column(sa.JSON)
    region_quotes: Mapped[list[str]] = mapped_column(sa.JSON)


class VersionAnswerRow(Base):
    """What a person said about one version of a document. It counts before what was read."""

    __tablename__ = "curation_version_answers"
    __table_args__ = (sa.Index(None, "project_id"),)

    document_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    #: A new version of the file needs a new answer.
    document_version: Mapped[int]
    #: Each of them is empty when the person left it as it was read.
    effective_from: Mapped[date | None]
    version: Mapped[str | None]
    regions: Mapped[list[str] | None] = mapped_column(sa.JSON(none_as_null=True))
    answered_by: Mapped[str]
    answered_at: Mapped[datetime]


class VersionLinkRow(Base):
    """A person said that these two are versions of one document."""

    __tablename__ = "curation_version_links"
    __table_args__ = (sa.Index(None, "project_id"),)

    #: The smaller ID first.
    one_id: Mapped[str] = mapped_column(primary_key=True)
    two_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    created_at: Mapped[datetime]


class VersionDecisionRow(Base):
    """An owner retired a document, kept it, or brought it back. The newest one counts.

    Rows never change, so together they are the history.
    """

    __tablename__ = "curation_version_decisions"
    __table_args__ = (sa.Index(None, "project_id"), sa.Index(None, "document_id"))

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    document_id: Mapped[str]
    document_version: Mapped[int]
    #: `retired`, `kept` or `brought_back`.
    kind: Mapped[str]
    #: The version that takes its place.
    successor_id: Mapped[str | None]
    successor_version: Mapped[int | None]
    #: The first day on which it is not used any more, when it was retired.
    retired_from: Mapped[date | None]
    #: What the person saw about both documents, see `OldVersions.evidence`.
    evidence: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    reason: Mapped[str]
    #: The owner of the document, as typed, and who typed it.
    owner_name: Mapped[str]
    entered_by: Mapped[str]
    decided_at: Mapped[datetime]


class DeletedOriginalRow(Base):
    """A document whose original the user deleted."""

    __tablename__ = "curation_deleted_originals"
    __table_args__ = (sa.Index(None, "project_id"),)

    document_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    deleted_at: Mapped[datetime]
    in_use: Mapped[bool] = mapped_column(server_default=sa.true())
    """Its chunks stay in use. False when the file was gone at its source already, or left out."""


class DatasetUseRow(Base):
    """A version of a dataset that was made from chunks."""

    __tablename__ = "curation_dataset_uses"
    __table_args__ = (sa.Index(None, "project_id"),)

    dataset_version_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    dataset_name: Mapped[str]
    created_at: Mapped[datetime]


class DatasetChunkRow(Base):
    """One chunk in one version of a dataset."""

    __tablename__ = "curation_dataset_chunks"
    __table_args__ = (sa.Index(None, "chunk_id"),)

    dataset_version_id: Mapped[str] = mapped_column(primary_key=True)
    chunk_id: Mapped[str] = mapped_column(primary_key=True)


class MapEntryRow(Base):
    """A term, another name of a term, or a link between two terms (CUR-9, CUR-10)."""

    __tablename__ = "curation_map_entries"
    __table_args__ = (
        sa.Index(None, "project_id", "state", "rank"),
        sa.Index(None, "project_id", "folded"),
        sa.Index(None, "project_id", "rank"),
        sa.Index(None, "term_id"),
        sa.Index(None, "target_id"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    #: `term`, `synonym` or `link`.
    kind: Mapped[str]
    #: The term that this name belongs to, or the one where the link begins.
    term_id: Mapped[str | None]
    #: Only for a link: how, and to which term.
    link_kind: Mapped[str | None]
    target_id: Mapped[str | None]
    #: The name as people read it, and its words as the app compares them. Empty for a link.
    text: Mapped[str]
    folded: Mapped[str]
    language: Mapped[str | None]
    #: Only for another name: `synonym`, `label` or `hidden`.
    role: Mapped[str | None]
    definition: Mapped[str]
    #: What the file of the customer calls it. It never changes.
    identifier: Mapped[str | None]
    #: What the file said about it last time, so that only a real change comes up again.
    file_digest: Mapped[str | None]
    #: `model`, `file` or `person`, and the name of the model or the file.
    origin: Mapped[str]
    source_name: Mapped[str]
    #: `draft`, `confirmed` or `rejected`.
    state: Mapped[str]
    #: Why it went back to a draft.
    reason: Mapped[str | None]
    #: Only what a model found: how certain the app is, and the two numbers behind it.
    confidence: Mapped[float | None]
    found: Mapped[int]
    asked: Mapped[int]
    #: So many chunks have it. Nothing until the app has looked.
    places: Mapped[int | None]
    #: The order for review, the least certain first. It ends with the ID, so each one is different.
    rank: Mapped[str]
    made_at: Mapped[datetime]
    decided_by: Mapped[str | None]
    decided_at: Mapped[datetime | None]


class MapPassageRow(Base):
    """Where an entry of the concept map comes from."""

    __tablename__ = "curation_map_passages"
    __table_args__ = (
        sa.Index(None, "entry_id"),
        sa.Index(None, "project_id", "document_id"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    entry_id: Mapped[str]
    document_id: Mapped[str]
    chunk_id: Mapped[str]
    #: The sentences that say it, redacted like the chunk.
    quote: Mapped[str]
    #: The document does not say this any more.
    gone: Mapped[bool]


# ---- The concept map for one model line (CUR-11, CUR-13) -----------------------------


class MapLineRow(Base):
    """The switch of a model line, and the newest numbers. A line without a row has the map off."""

    __tablename__ = "curation_map_lines"
    __table_args__ = (sa.Index(None, "project_id"),)

    line_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]

    uses_map: Mapped[bool]
    trial_id: Mapped[str | None]
    """The comparison that the switch follows."""
    reason: Mapped[str]
    """Why it is on or off, in one sentence."""
    changed_by: Mapped[str | None]
    changed_at: Mapped[datetime | None]

    fewest_pairs: Mapped[int]
    fewest_cases: Mapped[int]
    model_id: Mapped[str | None]
    """The model that compares answers."""

    wanted: Mapped[list[str]] = mapped_column(sa.JSON)
    """What a run should do for this line."""
    dataset_version_id: Mapped[str | None]
    """The version that a person chose. None: the newest one."""
    counted_version_id: Mapped[str | None]
    """The version that the numbers are about."""
    counts: Mapped[dict[str, list[int]]] = mapped_column(sa.JSON)
    """Pairs and test cases of each term."""
    totals: Mapped[dict[str, int]] = mapped_column(sa.JSON)
    counted_at: Mapped[datetime | None]
    compared_at: Mapped[datetime | None]


class MapNeedRow(Base):
    """A term that a person marked as not needed for a line."""

    __tablename__ = "curation_map_not_needed"
    __table_args__ = (sa.Index(None, "project_id"),)

    line_id: Mapped[str] = mapped_column(primary_key=True)
    term_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    marked_by: Mapped[str]
    marked_at: Mapped[datetime]


class MapConflictRow(Base):
    """Two answers about the same term that cannot both be right. It holds no text of a pair."""

    __tablename__ = "curation_map_conflicts"
    __table_args__ = (sa.Index(None, "line_id", "state"), sa.Index(None, "project_id"))

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    line_id: Mapped[str]
    term_id: Mapped[str]
    dataset_version_id: Mapped[str]
    first_position: Mapped[int]
    first_digest: Mapped[str]
    second_position: Mapped[int]
    second_digest: Mapped[str]
    model_id: Mapped[str]
    state: Mapped[str]
    decided_by: Mapped[str | None]
    decided_at: Mapped[datetime | None]
    found_at: Mapped[datetime]


class MapCaseRow(Base):
    """A test case that somebody wrote because the map showed a gap."""

    __tablename__ = "curation_map_cases"
    __table_args__ = (sa.Index(None, "project_id"), sa.Index(None, "line_id"))

    test_set_id: Mapped[str] = mapped_column(primary_key=True)
    case_key: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    line_id: Mapped[str]
    term_id: Mapped[str]
    added_by: Mapped[str]
    added_at: Mapped[datetime]


class MapTrialRow(Base):
    """One run with the map against one without it. The result and the decision stay with the line."""

    __tablename__ = "curation_map_trials"
    __table_args__ = (sa.Index(None, "line_id"), sa.Index(None, "project_id"))

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str]
    line_id: Mapped[str]

    from_run_id: Mapped[str]
    """The training whose choices both runs take."""
    from_dataset_id: Mapped[str]
    """The dataset version that both begin with."""
    test_set_id: Mapped[str]
    test_set_version: Mapped[int]
    most_passages: Mapped[int]
    passages: Mapped[dict[str, list[str]]] = mapped_column(sa.JSON)
    """The passages that each side gets new pairs from."""
    term_ids: Mapped[list[str]] = mapped_column(sa.JSON)
    warnings: Mapped[list[str]] = mapped_column(sa.JSON)

    state: Mapped[str]
    step: Mapped[str]
    reason: Mapped[str | None]
    next_step: Mapped[str | None]
    screen_path: Mapped[str | None]
    sides: Mapped[dict[str, dict[str, Any]]] = mapped_column(sa.JSON)
    """What each side has made so far."""
    result: Mapped[dict[str, Any] | None] = mapped_column(sa.JSON)
    decision: Mapped[str | None]
    decided_by: Mapped[str | None]
    decided_at: Mapped[datetime | None]

    started_by: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    started_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]
