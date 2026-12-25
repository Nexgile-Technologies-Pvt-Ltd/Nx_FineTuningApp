"""The tables of the `datasets` module.

How they fit together:

* `datasets_dataset` is a name with versions.
* `datasets_version` is a draft, a frozen version, or what is left of a deleted one.
* `datasets_row` holds the text of a row. A row is written once and never changed. An edit
  writes a new one with the same `row_key`, and `previous_rev` points to the original.
* `datasets_member` says which row stands at which place in which version, and holds what
  belongs to that version only: the split, the check, the review and why a row is left out.

Two versions share the rows they have in common, so a new version costs little space.

`TRIGGERS` makes the database itself refuse a change to a frozen version. No screen, call
or job can get past that by mistake.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db

# SQLite numbers rows by itself only for a column of the type INTEGER.
BigInt = BigInteger().with_variant(Integer(), "sqlite")


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `datasets_`."""

    metadata = db.metadata_for("datasets")
    type_annotation_map = db.TYPES


class CounterRecord(Base):
    """Numbers that only go up.

    `row` is the last `rev` given out, so that numbers of deleted rows are never used again.
    `tests <line ID>` counts the changes to the test sets of a model line.
    """

    __tablename__ = "datasets_counter"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[int] = mapped_column(BigInt)


class DatasetRecord(Base):
    __tablename__ = "datasets_dataset"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(36), index=True)
    line_id: Mapped[str | None] = mapped_column(String(36), index=True)
    name: Mapped[str]
    created_at: Mapped[datetime]


class VersionRecord(Base):
    __tablename__ = "datasets_version"
    __table_args__ = (UniqueConstraint("dataset_id", "number"),)

    key: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String(36), unique=True)
    dataset_id: Mapped[str] = mapped_column(ForeignKey("datasets_dataset.id"))
    number: Mapped[int] = mapped_column(Integer)
    # draft, frozen or deleted
    state: Mapped[str] = mapped_column(String(16))
    digest: Mapped[str | None] = mapped_column(String(64), index=True)
    parent_version_id: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[datetime]
    created_by: Mapped[str]
    frozen_at: Mapped[datetime | None]
    frozen_by: Mapped[str | None]
    deleted_at: Mapped[datetime | None]
    # Goes up with every change to the draft. Freezing and saved results compare it.
    changes: Mapped[int] = mapped_column(Integer, default=0)
    # The counts of a frozen version as JSON, so that a list of versions opens quickly.
    summary: Mapped[str | None]


class TeacherRow(Base):
    __tablename__ = "datasets_teacher"

    key: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=True)
    # SHA-256 over all fields, to find the same record again.
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    model_id: Mapped[str]
    provider: Mapped[str]
    terms_version: Mapped[str | None]
    prompt_version: Mapped[str | None]
    approver: Mapped[str | None]
    model_version: Mapped[str | None]
    terms_name: Mapped[str | None]
    approval_id: Mapped[str | None]


class PassageRow(Base):
    """A copy of where a passage came from, taken when the first row was made from it."""

    __tablename__ = "datasets_passage"

    key: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=True)
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    chunk_id: Mapped[str] = mapped_column(index=True)
    chunk_digest: Mapped[str] = mapped_column(String(64), index=True)
    document_id: Mapped[str] = mapped_column(index=True)
    document_name: Mapped[str]
    document_version: Mapped[str]
    document_digest: Mapped[str] = mapped_column(String(64))
    folder: Mapped[str]
    page: Mapped[int | None] = mapped_column(Integer)
    heading: Mapped[str | None]
    last_page: Mapped[int | None] = mapped_column(Integer)


class RowRecord(Base):
    __tablename__ = "datasets_row"

    rev: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=False)
    # Stays the same when a row is edited: the `rev` of its first text.
    row_key: Mapped[int] = mapped_column(BigInt)
    row_id: Mapped[str] = mapped_column(String(36), index=True)
    digest: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16))
    messages: Mapped[str]
    chosen: Mapped[str | None]
    rejected: Mapped[str | None]
    tools: Mapped[str | None]
    category: Mapped[str | None]
    origin: Mapped[str] = mapped_column(String(16))
    purpose: Mapped[str] = mapped_column(String(24))
    synthetic: Mapped[bool] = mapped_column(Boolean)
    teacher_key: Mapped[int | None] = mapped_column(ForeignKey("datasets_teacher.key"))
    written_by: Mapped[str | None]
    written_at: Mapped[datetime | None]
    previous_rev: Mapped[int | None] = mapped_column(BigInt, index=True)
    # The file that the row came from.
    import_key: Mapped[int | None] = mapped_column(ForeignKey("datasets_import.key"))
    created_at: Mapped[datetime]
    # The stored request of an agent that the row was made from.
    trace_id: Mapped[str | None]

    # Most rows have none, so the index holds only the others.
    __table_args__ = (
        Index(
            "ix_datasets_row_trace_id",
            "trace_id",
            sqlite_where=text("trace_id IS NOT NULL"),
            postgresql_where=text("trace_id IS NOT NULL"),
        ),
    )


class ImportRecord(Base):
    """A file that was read into a version. It stays when the version is deleted, because
    another version can still hold its rows."""

    __tablename__ = "datasets_import"

    key: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String(36), unique=True)
    version_key: Mapped[int] = mapped_column(ForeignKey("datasets_version.key"), index=True)
    job_id: Mapped[str] = mapped_column(String(36))
    file_digest: Mapped[str] = mapped_column(String(64))
    file_name: Mapped[str]
    file_size: Mapped[int] = mapped_column(BigInt)
    # What the user chose and said about the data, as JSON.
    settings: Mapped[str]
    # The model that wrote the answers, as the user says.
    teacher_key: Mapped[int | None] = mapped_column(ForeignKey("datasets_teacher.key"))
    active: Mapped[bool] = mapped_column(Boolean)
    # Records of the file that are done. The job goes on behind them.
    read: Mapped[int] = mapped_column(BigInt, default=0)
    added: Mapped[int] = mapped_column(BigInt, default=0)
    skipped: Mapped[int] = mapped_column(BigInt, default=0)
    noted: Mapped[int] = mapped_column(BigInt, default=0)
    # Counts by field and by format, as JSON.
    ignored: Mapped[str]
    shapes: Mapped[str]
    created_by: Mapped[str]
    created_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]


class ImportNoteRecord(Base):
    """A record of a file that was left out, or that lost something, with its place."""

    __tablename__ = "datasets_import_note"
    __table_args__ = ({"sqlite_with_rowid": False},)

    import_key: Mapped[int] = mapped_column(ForeignKey("datasets_import.key"), primary_key=True)
    number: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=False)
    place: Mapped[int] = mapped_column(BigInt)
    skipped: Mapped[bool] = mapped_column(Boolean)
    reason: Mapped[str]
    excerpt: Mapped[str]


class RowPassage(Base):
    __tablename__ = "datasets_row_passage"
    __table_args__ = (
        Index("ix_datasets_row_passage_passage_key", "passage_key"),
        {"sqlite_with_rowid": False},
    )

    rev: Mapped[int] = mapped_column(ForeignKey("datasets_row.rev"), primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    passage_key: Mapped[int] = mapped_column(ForeignKey("datasets_passage.key"))


class PreferenceRecord(Base):
    """What a preference row has besides its two answers. Like the row, it never changes."""

    __tablename__ = "datasets_preference"

    rev: Mapped[int] = mapped_column(
        ForeignKey("datasets_row.rev"), primary_key=True, autoincrement=False
    )
    # The same for all pairs with the same prompt.
    prompt_key: Mapped[bytes] = mapped_column(LargeBinary(16))
    reason: Mapped[str | None]
    mistake: Mapped[str | None] = mapped_column(String(16))
    harmful: Mapped[bool] = mapped_column(Boolean)
    rejected_teacher_key: Mapped[int | None] = mapped_column(ForeignKey("datasets_teacher.key"))


class SketchRecord(Base):
    """Marks of the question of a row, to find copies. See `similar.py`."""

    __tablename__ = "datasets_sketch"

    rev: Mapped[int] = mapped_column(
        ForeignKey("datasets_row.rev"), primary_key=True, autoincrement=False
    )
    numbers: Mapped[bytes] = mapped_column(LargeBinary(8))
    words: Mapped[bytes] = mapped_column(LargeBinary)
    sketch: Mapped[bytes] = mapped_column(LargeBinary(128))


class TextKeyRecord(Base):
    """A key for each question in a row. Rows with the same key ask the same."""

    __tablename__ = "datasets_text_key"
    __table_args__ = (Index("ix_datasets_text_key_rev", "rev"), {"sqlite_with_rowid": False})

    key: Mapped[bytes] = mapped_column(LargeBinary(16), primary_key=True)
    rev: Mapped[int] = mapped_column(ForeignKey("datasets_row.rev"), primary_key=True)


class TestCaseRecord(Base):
    """Marks of the test cases of a model line, to check each dataset change against them.

    The text itself is not kept here, because a test case can be blind.
    """

    # Stops pytest from collecting this class because of its name.
    __test__ = False

    __tablename__ = "datasets_test_case"
    __table_args__ = (Index("ix_datasets_test_case_line_id", "line_id"),)

    test_set_id: Mapped[str] = mapped_column(primary_key=True)
    case_id: Mapped[str] = mapped_column(primary_key=True)
    line_id: Mapped[str] = mapped_column(String(36))
    text_key: Mapped[bytes] = mapped_column(LargeBinary(16))
    numbers: Mapped[bytes] = mapped_column(LargeBinary(8))
    words: Mapped[bytes] = mapped_column(LargeBinary)
    sketch: Mapped[bytes] = mapped_column(LargeBinary(128))
    # JSON list
    chunk_digests: Mapped[str]


class SplitRecord(Base):
    """How the rows of a version were divided."""

    __tablename__ = "datasets_split"

    version_key: Mapped[int] = mapped_column(
        ForeignKey("datasets_version.key"), primary_key=True, autoincrement=False
    )
    seed: Mapped[int] = mapped_column(Integer)
    # Shares in percent.
    train: Mapped[int] = mapped_column(Integer)
    validation: Mapped[int] = mapped_column(Integer)
    test: Mapped[int] = mapped_column(Integer)
    made_at: Mapped[datetime]


class OverlapCheckRecord(Base):
    """The last overlap check of a version."""

    __tablename__ = "datasets_overlap_check"

    version_key: Mapped[int] = mapped_column(
        ForeignKey("datasets_version.key"), primary_key=True, autoincrement=False
    )
    # `changes` of the version, and the counter of the test sets, when it ran.
    changes: Mapped[int] = mapped_column(Integer)
    test_changes: Mapped[int] = mapped_column(BigInt)
    rows_checked: Mapped[int] = mapped_column(Integer)
    cases_checked: Mapped[int] = mapped_column(Integer)
    # All overlaps that were found. The table below keeps the first 10,000.
    found: Mapped[int] = mapped_column(Integer)
    # False when there were too many alike questions to compare all of them.
    complete: Mapped[bool] = mapped_column(Boolean, default=True)
    checked_at: Mapped[datetime]


class OverlapRecord(Base):
    __tablename__ = "datasets_overlap"

    version_key: Mapped[int] = mapped_column(
        ForeignKey("datasets_version.key"), primary_key=True, autoincrement=False
    )
    number: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    cause: Mapped[str] = mapped_column(String(16))
    similarity: Mapped[float] = mapped_column(Float)
    row_key: Mapped[int] = mapped_column(BigInt)
    # The test side: a row of this version, or a case of a test set.
    test_row_key: Mapped[int | None] = mapped_column(BigInt)
    test_set_id: Mapped[str | None]
    case_id: Mapped[str | None]
    # Names both texts. A decision for this pair ends when one of them changes.
    pair: Mapped[str] = mapped_column(String(64), index=True)


class OverlapDecisionRecord(Base):
    """The user wants to keep an overlap, and said why."""

    __tablename__ = "datasets_overlap_decision"

    pair: Mapped[str] = mapped_column(String(64), primary_key=True)
    reason: Mapped[str]
    decided_by: Mapped[str]
    decided_at: Mapped[datetime]


class MemberRecord(Base):
    __tablename__ = "datasets_member"
    __table_args__ = (
        UniqueConstraint("version_key", "row_key"),
        Index("ix_datasets_member_rev", "rev"),
        {"sqlite_with_rowid": False},
    )

    version_key: Mapped[int] = mapped_column(ForeignKey("datasets_version.key"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    rev: Mapped[int] = mapped_column(ForeignKey("datasets_row.rev"))
    row_key: Mapped[int] = mapped_column(BigInt)
    split: Mapped[str] = mapped_column(String(16))
    # True when the split put this row on its side, or when it came with a side.
    placed: Mapped[bool] = mapped_column(Boolean)
    check: Mapped[str] = mapped_column("check_result", String(16))
    # What the check found, with its reason.
    support_key: Mapped[int | None] = mapped_column(ForeignKey("datasets_support.key"))
    review: Mapped[str] = mapped_column(String(16))
    # The last decision of a reviewer about this text.
    review_key: Mapped[int | None] = mapped_column(ForeignKey("datasets_review.key"))
    # A person put this text back although the check rejected it, so the check leaves it in.
    kept: Mapped[bool] = mapped_column(Boolean, default=False)
    # Why this row is not part of the version. None for a row that is.
    left_out: Mapped[str | None] = mapped_column(String(32))


class UseRecord(Base):
    """A run or a model that uses a version."""

    __tablename__ = "datasets_use"

    version_key: Mapped[int] = mapped_column(ForeignKey("datasets_version.key"), primary_key=True)
    user_kind: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = mapped_column(primary_key=True)
    user_name: Mapped[str]
    recorded_at: Mapped[datetime]


class ComparisonRecord(Base):
    """The saved result of comparing two versions."""

    __tablename__ = "datasets_comparison"

    key: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String(36), unique=True)
    old_key: Mapped[int] = mapped_column(ForeignKey("datasets_version.key"))
    new_key: Mapped[int] = mapped_column(ForeignKey("datasets_version.key"))
    # `changes` of both versions when they were compared. A draft may have moved on.
    old_changes: Mapped[int] = mapped_column(Integer)
    new_changes: Mapped[int] = mapped_column(Integer)
    # running or done
    state: Mapped[str] = mapped_column(String(16))
    added: Mapped[int] = mapped_column(Integer, default=0)
    removed: Mapped[int] = mapped_column(Integer, default=0)
    changed: Mapped[int] = mapped_column(Integer, default=0)
    unchanged: Mapped[int] = mapped_column(Integer, default=0)
    order_changed: Mapped[bool] = mapped_column(Boolean, default=False)
    milliseconds: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime]


class ComparisonItem(Base):
    __tablename__ = "datasets_comparison_item"
    __table_args__ = ({"sqlite_with_rowid": False},)

    comparison_key: Mapped[int] = mapped_column(
        ForeignKey("datasets_comparison.key"), primary_key=True
    )
    # added, removed or changed
    change: Mapped[str] = mapped_column(String(8), primary_key=True)
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    old_position: Mapped[int | None] = mapped_column(Integer)
    new_position: Mapped[int | None] = mapped_column(Integer)


class RunRecord(Base):
    """A long piece of work with a model, such as writing pairs for every passage."""

    __tablename__ = "datasets_run"

    key: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String(36), unique=True)
    version_key: Mapped[int] = mapped_column(ForeignKey("datasets_version.key"), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    state: Mapped[str] = mapped_column(String(12))
    # JSON
    settings: Mapped[str]
    model_id: Mapped[str]
    prompt_version: Mapped[str]
    total: Mapped[int] = mapped_column(Integer)
    done: Mapped[int] = mapped_column(Integer, default=0)
    # What came out of it, for example pairs.
    made: Mapped[int] = mapped_column(Integer, default=0)
    empty: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)
    cost_micros: Mapped[int] = mapped_column(default=0)
    currency: Mapped[str | None] = mapped_column(String(3))
    # Calls whose price nobody knows. `cost_micros` does not hold them.
    unpriced_calls: Mapped[int] = mapped_column(Integer, default=0)
    # Why it stopped, and what to do about it.
    reason: Mapped[str | None]
    next_step: Mapped[str | None]
    created_by: Mapped[str]
    created_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    # Only the time in which it worked.
    milliseconds: Mapped[int] = mapped_column(default=0)


class RunItemRecord(Base):
    """One step of a run, for example one passage. It is done once, also after a stop."""

    __tablename__ = "datasets_run_item"
    __table_args__ = (
        Index("ix_datasets_run_item_state", "run_key", "state", "position"),
        {"sqlite_with_rowid": False},
    )

    run_key: Mapped[int] = mapped_column(ForeignKey("datasets_run.key"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    # The ID of the passage or of the row.
    target: Mapped[str]
    # open, done, empty or failed
    state: Mapped[str] = mapped_column(String(8))
    made: Mapped[int] = mapped_column(Integer, default=0)
    reason: Mapped[str | None]


class SupportRecord(Base):
    """What a check of one text against its passages found. A new check adds a new record."""

    __tablename__ = "datasets_support"

    key: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=True)
    rev: Mapped[int] = mapped_column(ForeignKey("datasets_row.rev"), index=True)
    result: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str]
    # The sentence of a passage that supports the answer, and which passage it is.
    sentence: Mapped[str | None]
    chunk_id: Mapped[str | None]
    # JSON: numbers, dates and names of the answer that no passage has.
    findings: Mapped[str]
    # The judge, in the same table as the teachers. None when only the rules looked.
    judge_key: Mapped[int | None] = mapped_column(ForeignKey("datasets_teacher.key"))
    checked_at: Mapped[datetime]
    # The judge found harmful content in the worse answer of a pair.
    harmful: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class SupportLabelRecord(Base):
    """What a person says about the same question, to measure the check."""

    __tablename__ = "datasets_support_label"

    rev: Mapped[int] = mapped_column(
        ForeignKey("datasets_row.rev"), primary_key=True, autoincrement=False
    )
    supported: Mapped[bool] = mapped_column(Boolean)
    labelled_by: Mapped[str]
    labelled_at: Mapped[datetime]


class RubricRecord(Base):
    """What a good row is, for a model line, or for a project when a dataset has no line.

    A change writes a new version, so that each decision can name the one it was made with.
    """

    __tablename__ = "datasets_rubric"
    __table_args__ = (UniqueConstraint("scope", "version"),)

    key: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=True)
    # The ID of the line or of the project.
    scope: Mapped[str] = mapped_column(String(36))
    version: Mapped[int] = mapped_column(Integer)
    # JSON list of sentences
    points: Mapped[str]
    created_by: Mapped[str]
    created_at: Mapped[datetime]


class MixRecord(Base):
    """What a version should consist of, for a model line, or for a project without lines.

    Like the rubric, a change writes a new version.
    """

    __tablename__ = "datasets_mix"
    __table_args__ = (
        UniqueConstraint("scope", "version"),
        {"info": {"projects": "scope or scope in projects_lines.id"}},
    )

    key: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=True)
    # The ID of the line or of the project.
    scope: Mapped[str] = mapped_column(String(36))
    version: Mapped[int] = mapped_column(Integer)
    # JSON, see `mix.MixSettings`
    settings: Mapped[str]
    created_by: Mapped[str]
    created_at: Mapped[datetime]


class MadeUpInTestRecord(Base):
    """The user allows made-up rows in the test data of a version, and said why."""

    __tablename__ = "datasets_made_up_in_test"

    version_key: Mapped[int] = mapped_column(
        ForeignKey("datasets_version.key"), primary_key=True, autoincrement=False
    )
    reason: Mapped[str]
    decided_by: Mapped[str]
    decided_at: Mapped[datetime]


class SearchRecord(Base):
    """A question whose answer should be in no document, and where it was looked for."""

    __tablename__ = "datasets_search"

    rev: Mapped[int] = mapped_column(
        ForeignKey("datasets_row.rev"), primary_key=True, autoincrement=False
    )
    # JSON list: words that a document with the answer would use, from the teacher.
    words: Mapped[str]
    # Names all passages that were searched, to see when documents came in since. None before.
    digest: Mapped[str | None] = mapped_column(String(64))
    # How many passages and documents that were.
    passages: Mapped[int] = mapped_column(Integer, default=0)
    documents: Mapped[int] = mapped_column(Integer, default=0)
    # JSON list: the IDs of the closest passages, the closest one first. The judge read these.
    closest: Mapped[str]
    searched_at: Mapped[datetime | None]


class ReviewRecord(Base):
    """What a reviewer decided about a text. It is written once. A new decision adds a new one."""

    __tablename__ = "datasets_review"

    key: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=True)
    version_key: Mapped[int] = mapped_column(ForeignKey("datasets_version.key"), index=True)
    rev: Mapped[int] = mapped_column(ForeignKey("datasets_row.rev"), index=True)
    # The text after an edit. `rev` then is the original.
    new_rev: Mapped[int | None] = mapped_column(ForeignKey("datasets_row.rev"), index=True)
    # accept, edit or reject
    decision: Mapped[str] = mapped_column(String(8))
    rubric_key: Mapped[int] = mapped_column(ForeignKey("datasets_rubric.key"))
    # JSON list: the points of the rubric that were not met, counted from 1.
    points: Mapped[str]
    comment: Mapped[str]
    decided_by: Mapped[str]
    decided_at: Mapped[datetime]
    # How long the row was on the screen.
    seconds: Mapped[float] = mapped_column(Float)


class ReviewSampleRecord(Base):
    """Rows that a person wants to look at, in a fixed order."""

    __tablename__ = "datasets_review_sample"

    key: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String(36), unique=True)
    version_key: Mapped[int] = mapped_column(ForeignKey("datasets_version.key"), index=True)
    # random, balanced or doubtful
    method: Mapped[str] = mapped_column(String(12))
    created_by: Mapped[str]
    created_at: Mapped[datetime]


class ReviewItemRecord(Base):
    __tablename__ = "datasets_review_item"
    __table_args__ = ({"sqlite_with_rowid": False},)

    sample_key: Mapped[int] = mapped_column(
        ForeignKey("datasets_review_sample.key"), primary_key=True
    )
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    row_key: Mapped[int] = mapped_column(BigInt)
    skipped: Mapped[bool] = mapped_column(Boolean)


class AnswerMarkRecord(Base):
    """Marks of a row to see which rows ask and answer the same. See `alike.py`.

    They are made when a check needs them. A row without a question or with several has empty ones,
    and takes no part.
    """

    __tablename__ = "datasets_answer_mark"

    rev: Mapped[int] = mapped_column(
        ForeignKey("datasets_row.rev"), primary_key=True, autoincrement=False
    )
    content: Mapped[bytes | None] = mapped_column(LargeBinary(16))
    answer: Mapped[bytes | None] = mapped_column(LargeBinary(16))
    context: Mapped[bytes | None] = mapped_column(LargeBinary(16))


class ComparedRecord(Base):
    """What a judge said about two answers. It holds for every row with the same texts."""

    __tablename__ = "datasets_compared"
    __table_args__ = ({"info": {"projects": "scope or scope in projects_lines.id"}},)

    # The ID of the line, or of the project when there is none.
    scope: Mapped[str] = mapped_column(String(36), primary_key=True)
    # See `alike.pair_key`.
    pair: Mapped[bytes] = mapped_column(LargeBinary(16), primary_key=True)
    # The two texts, see `alike.content_key`.
    first: Mapped[bytes] = mapped_column(LargeBinary(16))
    second: Mapped[bytes] = mapped_column(LargeBinary(16))
    # See `alike.Relation`.
    relation: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str]
    judge: Mapped[str]
    prompt_version: Mapped[str]
    compared_at: Mapped[datetime]


class RulingRecord(Base):
    """What a person decided about answers that contradict each other.

    It belongs to the model line, so it also holds for rows that come later.
    """

    __tablename__ = "datasets_ruling"
    __table_args__ = (
        Index("ix_datasets_ruling_scope", "scope"),
        {"info": {"projects": "scope or scope in projects_lines.id"}},
    )

    key: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String(36), unique=True)
    scope: Mapped[str] = mapped_column(String(36))
    # active, undone, replaced, or outdated when a document changed after the decision
    state: Mapped[str] = mapped_column(String(8))
    # A person said that this is no contradiction.
    dismissed: Mapped[bool] = mapped_column(Boolean)
    # The documents were sent back, because they were read badly.
    sent_back: Mapped[bool] = mapped_column(Boolean)
    comment: Mapped[str]
    decided_by: Mapped[str]
    decided_at: Mapped[datetime]
    # Why it does not hold any more.
    ended: Mapped[str | None]


class RulingAnswerRecord(Base):
    """One of the answers that a decision is about. It holds marks and no text."""

    __tablename__ = "datasets_ruling_answer"

    ruling_key: Mapped[int] = mapped_column(ForeignKey("datasets_ruling.key"), primary_key=True)
    place: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Which answer it is, from 1. Rows with the same answer in other words have the same number.
    number: Mapped[int] = mapped_column(Integer)
    # False: every row with this answer, or from its documents, is left out.
    keep: Mapped[bool] = mapped_column(Boolean)
    # When the answer is right, such as “in Bavaria”. It is written behind the question.
    condition: Mapped[str | None]
    context: Mapped[bytes] = mapped_column(LargeBinary(16))
    answer: Mapped[bytes] = mapped_column(LargeBinary(16))
    # The marks of the question, as in `SketchRecord`.
    numbers: Mapped[bytes] = mapped_column(LargeBinary(8))
    words: Mapped[bytes] = mapped_column(LargeBinary)
    sketch: Mapped[bytes] = mapped_column(LargeBinary(128))
    # JSON list of the documents: id, name, the version that the row cites, and the version that
    # the document had when the decision was made.
    sources: Mapped[str]


class RuledRecord(Base):
    """A row that a decision applies to, as the last check found it."""

    __tablename__ = "datasets_ruled"
    __table_args__ = (Index("ix_datasets_ruled_ruling_key", "ruling_key"),)

    version_key: Mapped[int] = mapped_column(ForeignKey("datasets_version.key"), primary_key=True)
    row_key: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=False)
    ruling_key: Mapped[int] = mapped_column(ForeignKey("datasets_ruling.key"))
    # The number of the answer in the decision.
    number: Mapped[int] = mapped_column(Integer)


class GroupRecord(Base):
    """Rows of a version that ask the same, as the last check found them."""

    __tablename__ = "datasets_group"

    version_key: Mapped[int] = mapped_column(ForeignKey("datasets_version.key"), primary_key=True)
    # Made from its rows, so it stays the same while they do.
    name: Mapped[str] = mapped_column(String(16), primary_key=True)
    number: Mapped[int] = mapped_column(Integer)
    # copies, contradiction, or unclear when nobody has compared the answers yet
    kind: Mapped[str] = mapped_column(String(13))
    # Copies only: all but one are left out.
    merged: Mapped[bool] = mapped_column(Boolean)
    reason: Mapped[str]


class GroupRowRecord(Base):
    __tablename__ = "datasets_group_row"
    __table_args__ = (
        ForeignKeyConstraint(
            ["version_key", "name"], ["datasets_group.version_key", "datasets_group.name"]
        ),
    )

    version_key: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(16), primary_key=True)
    row_key: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=False)
    # Rows with the same number answer the same. Counted from 1.
    answer: Mapped[int] = mapped_column(Integer)


class GroupCheckRecord(Base):
    """When the rows of a version were last grouped, and what was found."""

    __tablename__ = "datasets_group_check"

    version_key: Mapped[int] = mapped_column(
        ForeignKey("datasets_version.key"), primary_key=True, autoincrement=False
    )
    # The changes of the version, and the decisions and comparisons of the line, at that time.
    changes: Mapped[int] = mapped_column(Integer)
    decisions: Mapped[int] = mapped_column(Integer)
    rows_checked: Mapped[int] = mapped_column(Integer)
    # False when a question had too many different answers to compare all of them.
    complete: Mapped[bool] = mapped_column(Boolean)
    checked_at: Mapped[datetime]


class CallersRecord(Base):
    """Who can call the models of a line, as a person said it."""

    __tablename__ = "datasets_callers"

    line_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # People and groups with their names and logins, as JSON.
    parties: Mapped[str]
    said_by: Mapped[str]
    said_at: Mapped[datetime]


class OverrideRecord(Base):
    """A person allowed that people can call a model although they may not see all of its documents."""

    __tablename__ = "datasets_override"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    line_id: Mapped[str] = mapped_column(String(36), index=True)
    version_id: Mapped[str] = mapped_column(String(36))
    reason: Mapped[str]
    # The kind and login of each caller, with the digest of each list that leaves them out, as JSON.
    allowed: Mapped[str]
    # What the person saw: the callers and the names of the documents, as JSON.
    shown: Mapped[str]
    made_by: Mapped[str]
    made_at: Mapped[datetime]
    ended_by: Mapped[str | None]
    ended_at: Mapped[datetime | None]


class SharedPlanRecord(Base):
    """Which experts review which categories, for a model line, or for a project without lines.

    Like the rubric, a change writes a new version.
    """

    __tablename__ = "datasets_shared_plan"
    __table_args__ = (
        UniqueConstraint("scope", "version"),
        {"info": {"projects": "scope or scope in projects_lines.id"}},
    )

    key: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=True)
    # The ID of the line or of the project.
    scope: Mapped[str] = mapped_column(String(36))
    version: Mapped[int] = mapped_column(Integer)
    # JSON, see `shared_review.SharedPlan`. None when the review by several experts was switched off.
    settings: Mapped[str | None]
    created_by: Mapped[str]
    created_at: Mapped[datetime]


class SharedRoundRecord(Base):
    """One time that several experts looked at a sample of a version."""

    __tablename__ = "datasets_shared_round"

    key: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String(36), unique=True)
    version_key: Mapped[int] = mapped_column(ForeignKey("datasets_version.key"), index=True)
    plan_key: Mapped[int] = mapped_column(ForeignKey("datasets_shared_plan.key"))
    # The points that the answers of this round speak of.
    rubric_key: Mapped[int] = mapped_column(ForeignKey("datasets_rubric.key"))
    started_by: Mapped[str]
    started_at: Mapped[datetime]


class SharedCategoryRecord(Base):
    """A category of a round."""

    __tablename__ = "datasets_shared_category"

    key: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=True)
    round_key: Mapped[int] = mapped_column(ForeignKey("datasets_shared_round.key"), index=True)
    # None for rows without a category.
    category: Mapped[str | None]
    # How many rows the version had in it when the round began.
    rows: Mapped[int] = mapped_column(Integer)
    # Somebody allowed the release although the agreement is below the minimum.
    allowed_reason: Mapped[str | None]
    allowed_by: Mapped[str | None]
    allowed_at: Mapped[datetime | None]


class SharedItemRecord(Base):
    """A row that several experts judge."""

    __tablename__ = "datasets_shared_item"

    key: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=True)
    category_key: Mapped[int] = mapped_column(
        ForeignKey("datasets_shared_category.key"), index=True
    )
    row_key: Mapped[int] = mapped_column(BigInt)
    # The text that they judge. When the row gets another one, their answers do not count for it.
    rev: Mapped[int] = mapped_column(ForeignKey("datasets_row.rev"), index=True)
    # See `shared_review.ItemState`
    state: Mapped[str] = mapped_column(String(10))
    decided_by: Mapped[str | None]
    decided_at: Mapped[datetime | None]


class SharedTaskRecord(Base):
    """One expert and one row."""

    __tablename__ = "datasets_shared_task"

    key: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=True)
    item_key: Mapped[int] = mapped_column(ForeignKey("datasets_shared_item.key"), index=True)
    # The ID and the name of the expert. None while there is nobody for it.
    person_id: Mapped[str | None] = mapped_column(String(100), index=True)
    person_name: Mapped[str | None]
    # See `shared_review.TaskState`
    state: Mapped[str] = mapped_column(String(10))
    assigned_at: Mapped[datetime]
    due_at: Mapped[datetime]
    # accept or reject
    answer: Mapped[str | None] = mapped_column(String(8))
    # JSON list: the points of the rubric that are not met, counted from 1.
    points: Mapped[str | None]
    comment: Mapped[str | None]
    # How long the row was on the screen.
    seconds: Mapped[float | None] = mapped_column(Float)
    answered_at: Mapped[datetime | None]
