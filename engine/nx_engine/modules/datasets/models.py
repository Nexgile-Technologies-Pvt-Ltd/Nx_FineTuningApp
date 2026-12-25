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
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# SQLite numbers rows by itself only for a column of the type INTEGER.
BigInt = BigInteger().with_variant(Integer(), "sqlite")


class Base(DeclarativeBase):
    metadata = MetaData()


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
    name: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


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
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(Text)
    frozen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    frozen_by: Mapped[str | None] = mapped_column(Text)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Goes up with every change to the draft. Freezing and saved results compare it.
    changes: Mapped[int] = mapped_column(Integer, default=0)
    # The counts of a frozen version as JSON, so that a list of versions opens quickly.
    summary: Mapped[str | None] = mapped_column(Text)


class TeacherRow(Base):
    __tablename__ = "datasets_teacher"

    key: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=True)
    # SHA-256 over all fields, to find the same record again.
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    model_id: Mapped[str] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(Text)
    terms_version: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str | None] = mapped_column(Text)
    approver: Mapped[str | None] = mapped_column(Text)
    model_version: Mapped[str | None] = mapped_column(Text)
    terms_name: Mapped[str | None] = mapped_column(Text)
    approval_id: Mapped[str | None] = mapped_column(Text)


class PassageRow(Base):
    """A copy of where a passage came from, taken when the first row was made from it."""

    __tablename__ = "datasets_passage"

    key: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=True)
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    chunk_id: Mapped[str] = mapped_column(Text, index=True)
    chunk_digest: Mapped[str] = mapped_column(String(64), index=True)
    document_id: Mapped[str] = mapped_column(Text, index=True)
    document_name: Mapped[str] = mapped_column(Text)
    document_version: Mapped[str] = mapped_column(Text)
    document_digest: Mapped[str] = mapped_column(String(64))
    folder: Mapped[str] = mapped_column(Text)
    page: Mapped[int | None] = mapped_column(Integer)
    heading: Mapped[str | None] = mapped_column(Text)


class RowRecord(Base):
    __tablename__ = "datasets_row"

    rev: Mapped[int] = mapped_column(BigInt, primary_key=True, autoincrement=False)
    # Stays the same when a row is edited: the `rev` of its first text.
    row_key: Mapped[int] = mapped_column(BigInt)
    row_id: Mapped[str] = mapped_column(String(36), index=True)
    digest: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16))
    messages: Mapped[str] = mapped_column(Text)
    chosen: Mapped[str | None] = mapped_column(Text)
    rejected: Mapped[str | None] = mapped_column(Text)
    tools: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(Text)
    origin: Mapped[str] = mapped_column(String(16))
    purpose: Mapped[str] = mapped_column(String(24))
    synthetic: Mapped[bool] = mapped_column(Boolean)
    teacher_key: Mapped[int | None] = mapped_column(ForeignKey("datasets_teacher.key"))
    written_by: Mapped[str | None] = mapped_column(Text)
    written_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    previous_rev: Mapped[int | None] = mapped_column(BigInt, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RowPassage(Base):
    __tablename__ = "datasets_row_passage"
    __table_args__ = (
        Index("ix_datasets_row_passage_passage_key", "passage_key"),
        {"sqlite_with_rowid": False},
    )

    rev: Mapped[int] = mapped_column(ForeignKey("datasets_row.rev"), primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    passage_key: Mapped[int] = mapped_column(ForeignKey("datasets_passage.key"))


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

    __tablename__ = "datasets_test_case"
    __table_args__ = (Index("ix_datasets_test_case_line_id", "line_id"),)

    test_set_id: Mapped[str] = mapped_column(Text, primary_key=True)
    case_id: Mapped[str] = mapped_column(Text, primary_key=True)
    line_id: Mapped[str] = mapped_column(String(36))
    text_key: Mapped[bytes] = mapped_column(LargeBinary(16))
    numbers: Mapped[bytes] = mapped_column(LargeBinary(8))
    words: Mapped[bytes] = mapped_column(LargeBinary)
    sketch: Mapped[bytes] = mapped_column(LargeBinary(128))
    # JSON list
    chunk_digests: Mapped[str] = mapped_column(Text)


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
    made_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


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
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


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
    test_set_id: Mapped[str | None] = mapped_column(Text)
    case_id: Mapped[str | None] = mapped_column(Text)
    # Names both texts. A decision for this pair ends when one of them changes.
    pair: Mapped[str] = mapped_column(String(64), index=True)


class OverlapDecisionRecord(Base):
    """The user wants to keep an overlap, and said why."""

    __tablename__ = "datasets_overlap_decision"

    pair: Mapped[str] = mapped_column(String(64), primary_key=True)
    reason: Mapped[str] = mapped_column(Text)
    decided_by: Mapped[str] = mapped_column(Text)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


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
    review: Mapped[str] = mapped_column(String(16))
    # Why this row is not part of the version. None for a row that is.
    left_out: Mapped[str | None] = mapped_column(String(32))


class UseRecord(Base):
    """A run or a model that uses a version."""

    __tablename__ = "datasets_use"

    version_key: Mapped[int] = mapped_column(ForeignKey("datasets_version.key"), primary_key=True)
    user_kind: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = mapped_column(Text, primary_key=True)
    user_name: Mapped[str] = mapped_column(Text)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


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
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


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


_FROZEN = "datasets: this version is frozen"
_FIXED = "datasets: a stored row never changes"

# Each entry: name, table, operation, condition, message.
_RULES = (
    (
        "datasets_member_insert",
        "datasets_member",
        "INSERT",
        "(SELECT state FROM datasets_version WHERE key = NEW.version_key) <> 'draft'",
        _FROZEN,
    ),
    (
        "datasets_member_update",
        "datasets_member",
        "UPDATE",
        "(SELECT state FROM datasets_version WHERE key = OLD.version_key) <> 'draft'"
        " OR NEW.version_key <> OLD.version_key",
        _FROZEN,
    ),
    (
        "datasets_member_delete",
        "datasets_member",
        "DELETE",
        "(SELECT state FROM datasets_version WHERE key = OLD.version_key) = 'frozen'",
        _FROZEN,
    ),
    (
        "datasets_version_update",
        "datasets_version",
        "UPDATE",
        "OLD.state <> 'draft' AND (NEW.state = 'draft' OR NEW.id <> OLD.id"
        " OR NEW.key <> OLD.key OR NEW.dataset_id <> OLD.dataset_id"
        " OR NEW.number <> OLD.number OR NEW.digest <> OLD.digest OR NEW.digest IS NULL"
        " OR NEW.frozen_at <> OLD.frozen_at OR NEW.changes <> OLD.changes)",
        _FROZEN,
    ),
    (
        "datasets_version_delete",
        "datasets_version",
        "DELETE",
        "OLD.state = 'frozen'",
        _FROZEN,
    ),
    ("datasets_row_update", "datasets_row", "UPDATE", "1 = 1", _FIXED),
    (
        "datasets_row_delete",
        "datasets_row",
        "DELETE",
        "EXISTS (SELECT 1 FROM datasets_member WHERE rev = OLD.rev)",
        _FIXED,
    ),
    ("datasets_row_passage_update", "datasets_row_passage", "UPDATE", "1 = 1", _FIXED),
    (
        "datasets_row_passage_delete",
        "datasets_row_passage",
        "DELETE",
        "EXISTS (SELECT 1 FROM datasets_member WHERE rev = OLD.rev)",
        _FIXED,
    ),
    ("datasets_passage_update", "datasets_passage", "UPDATE", "1 = 1", _FIXED),
    ("datasets_teacher_update", "datasets_teacher", "UPDATE", "1 = 1", _FIXED),
)


def trigger_statements(dialect: str) -> list[str]:
    """The statements that make the database protect frozen versions and stored rows."""
    if dialect == "sqlite":
        return [
            f"CREATE TRIGGER {name} BEFORE {operation} ON {table} WHEN {condition} "
            f"BEGIN SELECT RAISE(ABORT, '{message}'); END"
            for name, table, operation, condition, message in _RULES
        ]
    if dialect == "postgresql":
        out = []
        for name, table, operation, condition, message in _RULES:
            result = "OLD" if operation == "DELETE" else "NEW"
            out.append(
                f"CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
                f"IF {condition} THEN RAISE EXCEPTION '{message}'; END IF; "
                f"RETURN {result}; END $$"
            )
            out.append(
                f"CREATE TRIGGER {name} BEFORE {operation} ON {table} "
                f"FOR EACH ROW EXECUTE FUNCTION {name}()"
            )
        return out
    raise ValueError(f"No rules for the database {dialect}.")
