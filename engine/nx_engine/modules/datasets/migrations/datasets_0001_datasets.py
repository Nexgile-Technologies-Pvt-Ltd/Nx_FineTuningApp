"""The tables of datasets, and the triggers that protect frozen versions.

SQLite drops the triggers of a table that a later migration changes with `batch_alter_table`. Such a
migration has to create them again.

Revision: datasets_0001
After: nothing
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "datasets_0001"
down_revision = None
branch_labels = None
depends_on = None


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


def _trigger_statements(dialect: str) -> list[str]:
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


def upgrade() -> None:
    op.create_table(
        "datasets_counter",
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("value", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.PrimaryKeyConstraint("name", name=op.f("pk_datasets_counter")),
    )
    op.create_table(
        "datasets_dataset",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("line_id", sa.String(length=36), nullable=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_datasets_dataset")),
    )
    with op.batch_alter_table("datasets_dataset", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_datasets_dataset_line_id"), ["line_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_datasets_dataset_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "datasets_overlap_decision",
        sa.Column("pair", sa.String(length=64), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("decided_by", sa.Text(), nullable=False),
        sa.Column("decided_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("pair", name=op.f("pk_datasets_overlap_decision")),
    )
    op.create_table(
        "datasets_passage",
        sa.Column(
            "key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("chunk_id", sa.Text(), nullable=False),
        sa.Column("chunk_digest", sa.String(length=64), nullable=False),
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("document_name", sa.Text(), nullable=False),
        sa.Column("document_version", sa.Text(), nullable=False),
        sa.Column("document_digest", sa.String(length=64), nullable=False),
        sa.Column("folder", sa.Text(), nullable=False),
        sa.Column("page", sa.Integer(), nullable=True),
        sa.Column("heading", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_datasets_passage")),
        sa.UniqueConstraint("fingerprint", name=op.f("uq_datasets_passage_fingerprint")),
    )
    with op.batch_alter_table("datasets_passage", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_datasets_passage_chunk_digest"), ["chunk_digest"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_datasets_passage_chunk_id"), ["chunk_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_datasets_passage_document_id"), ["document_id"], unique=False
        )

    op.create_table(
        "datasets_rubric",
        sa.Column(
            "key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("scope", sa.String(length=36), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("points", sa.Text(), nullable=False),
        sa.Column("created_by", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_datasets_rubric")),
        sa.UniqueConstraint("scope", "version", name=op.f("uq_datasets_rubric_scope_version")),
    )
    op.create_table(
        "datasets_teacher",
        sa.Column(
            "key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("terms_version", sa.Text(), nullable=True),
        sa.Column("prompt_version", sa.Text(), nullable=True),
        sa.Column("approver", sa.Text(), nullable=True),
        sa.Column("model_version", sa.Text(), nullable=True),
        sa.Column("terms_name", sa.Text(), nullable=True),
        sa.Column("approval_id", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_datasets_teacher")),
        sa.UniqueConstraint("fingerprint", name=op.f("uq_datasets_teacher_fingerprint")),
    )
    op.create_table(
        "datasets_test_case",
        sa.Column("test_set_id", sa.Text(), nullable=False),
        sa.Column("case_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.String(length=36), nullable=False),
        sa.Column("text_key", sa.LargeBinary(length=16), nullable=False),
        sa.Column("numbers", sa.LargeBinary(length=8), nullable=False),
        sa.Column("words", sa.LargeBinary(), nullable=False),
        sa.Column("sketch", sa.LargeBinary(length=128), nullable=False),
        sa.Column("chunk_digests", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("test_set_id", "case_id", name=op.f("pk_datasets_test_case")),
    )
    with op.batch_alter_table("datasets_test_case", schema=None) as batch_op:
        batch_op.create_index("ix_datasets_test_case_line_id", ["line_id"], unique=False)

    op.create_table(
        "datasets_version",
        sa.Column(
            "key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("dataset_id", sa.String(length=36), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("digest", sa.String(length=64), nullable=True),
        sa.Column("parent_version_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("created_by", sa.Text(), nullable=False),
        sa.Column("frozen_at", UtcDateTime(), nullable=True),
        sa.Column("frozen_by", sa.Text(), nullable=True),
        sa.Column("deleted_at", UtcDateTime(), nullable=True),
        sa.Column("changes", sa.Integer(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["datasets_dataset.id"],
            name=op.f("fk_datasets_version_dataset_id_datasets_dataset"),
        ),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_datasets_version")),
        sa.UniqueConstraint(
            "dataset_id", "number", name=op.f("uq_datasets_version_dataset_id_number")
        ),
        sa.UniqueConstraint("id", name=op.f("uq_datasets_version_id")),
    )
    with op.batch_alter_table("datasets_version", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_datasets_version_digest"), ["digest"], unique=False)

    op.create_table(
        "datasets_comparison",
        sa.Column(
            "key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("old_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("new_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("old_changes", sa.Integer(), nullable=False),
        sa.Column("new_changes", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("added", sa.Integer(), nullable=False),
        sa.Column("removed", sa.Integer(), nullable=False),
        sa.Column("changed", sa.Integer(), nullable=False),
        sa.Column("unchanged", sa.Integer(), nullable=False),
        sa.Column("order_changed", sa.Boolean(), nullable=False),
        sa.Column("milliseconds", sa.Integer(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["new_key"],
            ["datasets_version.key"],
            name=op.f("fk_datasets_comparison_new_key_datasets_version"),
        ),
        sa.ForeignKeyConstraint(
            ["old_key"],
            ["datasets_version.key"],
            name=op.f("fk_datasets_comparison_old_key_datasets_version"),
        ),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_datasets_comparison")),
        sa.UniqueConstraint("id", name=op.f("uq_datasets_comparison_id")),
    )
    op.create_table(
        "datasets_import",
        sa.Column(
            "key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column(
            "version_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False
        ),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("file_digest", sa.String(length=64), nullable=False),
        sa.Column("file_name", sa.Text(), nullable=False),
        sa.Column(
            "file_size", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False
        ),
        sa.Column("settings", sa.Text(), nullable=False),
        sa.Column(
            "teacher_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True
        ),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("read", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("added", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("skipped", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("noted", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("ignored", sa.Text(), nullable=False),
        sa.Column("shapes", sa.Text(), nullable=False),
        sa.Column("created_by", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("finished_at", UtcDateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["teacher_key"],
            ["datasets_teacher.key"],
            name=op.f("fk_datasets_import_teacher_key_datasets_teacher"),
        ),
        sa.ForeignKeyConstraint(
            ["version_key"],
            ["datasets_version.key"],
            name=op.f("fk_datasets_import_version_key_datasets_version"),
        ),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_datasets_import")),
        sa.UniqueConstraint("id", name=op.f("uq_datasets_import_id")),
    )
    with op.batch_alter_table("datasets_import", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_datasets_import_version_key"), ["version_key"], unique=False
        )

    op.create_table(
        "datasets_overlap",
        sa.Column(
            "version_key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=False,
            nullable=False,
        ),
        sa.Column("number", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("cause", sa.String(length=16), nullable=False),
        sa.Column("similarity", sa.Float(), nullable=False),
        sa.Column("row_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column(
            "test_row_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True
        ),
        sa.Column("test_set_id", sa.Text(), nullable=True),
        sa.Column("case_id", sa.Text(), nullable=True),
        sa.Column("pair", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_key"],
            ["datasets_version.key"],
            name=op.f("fk_datasets_overlap_version_key_datasets_version"),
        ),
        sa.PrimaryKeyConstraint("version_key", "number", name=op.f("pk_datasets_overlap")),
    )
    with op.batch_alter_table("datasets_overlap", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_datasets_overlap_pair"), ["pair"], unique=False)

    op.create_table(
        "datasets_overlap_check",
        sa.Column(
            "version_key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=False,
            nullable=False,
        ),
        sa.Column("changes", sa.Integer(), nullable=False),
        sa.Column(
            "test_changes", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False
        ),
        sa.Column("rows_checked", sa.Integer(), nullable=False),
        sa.Column("cases_checked", sa.Integer(), nullable=False),
        sa.Column("found", sa.Integer(), nullable=False),
        sa.Column("complete", sa.Boolean(), nullable=False),
        sa.Column("checked_at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_key"],
            ["datasets_version.key"],
            name=op.f("fk_datasets_overlap_check_version_key_datasets_version"),
        ),
        sa.PrimaryKeyConstraint("version_key", name=op.f("pk_datasets_overlap_check")),
    )
    op.create_table(
        "datasets_review_sample",
        sa.Column(
            "key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column(
            "version_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False
        ),
        sa.Column("method", sa.String(length=12), nullable=False),
        sa.Column("created_by", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_key"],
            ["datasets_version.key"],
            name=op.f("fk_datasets_review_sample_version_key_datasets_version"),
        ),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_datasets_review_sample")),
        sa.UniqueConstraint("id", name=op.f("uq_datasets_review_sample_id")),
    )
    with op.batch_alter_table("datasets_review_sample", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_datasets_review_sample_version_key"), ["version_key"], unique=False
        )

    op.create_table(
        "datasets_run",
        sa.Column(
            "key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column(
            "version_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False
        ),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("state", sa.String(length=12), nullable=False),
        sa.Column("settings", sa.Text(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("total", sa.Integer(), nullable=False),
        sa.Column("done", sa.Integer(), nullable=False),
        sa.Column("made", sa.Integer(), nullable=False),
        sa.Column("empty", sa.Integer(), nullable=False),
        sa.Column("failed", sa.Integer(), nullable=False),
        sa.Column("input_tokens", sa.BigInteger(), nullable=False),
        sa.Column("output_tokens", sa.BigInteger(), nullable=False),
        sa.Column("cost_micros", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=True),
        sa.Column("unpriced_calls", sa.Integer(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("next_step", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("finished_at", UtcDateTime(), nullable=True),
        sa.Column("milliseconds", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_key"],
            ["datasets_version.key"],
            name=op.f("fk_datasets_run_version_key_datasets_version"),
        ),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_datasets_run")),
        sa.UniqueConstraint("id", name=op.f("uq_datasets_run_id")),
    )
    with op.batch_alter_table("datasets_run", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_datasets_run_version_key"), ["version_key"], unique=False
        )

    op.create_table(
        "datasets_split",
        sa.Column(
            "version_key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=False,
            nullable=False,
        ),
        sa.Column("seed", sa.Integer(), nullable=False),
        sa.Column("train", sa.Integer(), nullable=False),
        sa.Column("validation", sa.Integer(), nullable=False),
        sa.Column("test", sa.Integer(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_key"],
            ["datasets_version.key"],
            name=op.f("fk_datasets_split_version_key_datasets_version"),
        ),
        sa.PrimaryKeyConstraint("version_key", name=op.f("pk_datasets_split")),
    )
    op.create_table(
        "datasets_use",
        sa.Column(
            "version_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False
        ),
        sa.Column("user_kind", sa.String(length=32), nullable=False),
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("user_name", sa.Text(), nullable=False),
        sa.Column("recorded_at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_key"],
            ["datasets_version.key"],
            name=op.f("fk_datasets_use_version_key_datasets_version"),
        ),
        sa.PrimaryKeyConstraint(
            "version_key", "user_kind", "user_id", name=op.f("pk_datasets_use")
        ),
    )
    op.create_table(
        "datasets_comparison_item",
        sa.Column(
            "comparison_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False
        ),
        sa.Column("change", sa.String(length=8), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("old_position", sa.Integer(), nullable=True),
        sa.Column("new_position", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["comparison_key"],
            ["datasets_comparison.key"],
            name=op.f("fk_datasets_comparison_item_comparison_key_datasets_comparison"),
        ),
        sa.PrimaryKeyConstraint(
            "comparison_key", "change", "number", name=op.f("pk_datasets_comparison_item")
        ),
        sqlite_with_rowid=False,
    )
    op.create_table(
        "datasets_import_note",
        sa.Column(
            "import_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False
        ),
        sa.Column(
            "number",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=False,
            nullable=False,
        ),
        sa.Column("place", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("skipped", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("excerpt", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["import_key"],
            ["datasets_import.key"],
            name=op.f("fk_datasets_import_note_import_key_datasets_import"),
        ),
        sa.PrimaryKeyConstraint("import_key", "number", name=op.f("pk_datasets_import_note")),
        sqlite_with_rowid=False,
    )
    op.create_table(
        "datasets_review_item",
        sa.Column(
            "sample_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("row_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("skipped", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["sample_key"],
            ["datasets_review_sample.key"],
            name=op.f("fk_datasets_review_item_sample_key_datasets_review_sample"),
        ),
        sa.PrimaryKeyConstraint("sample_key", "position", name=op.f("pk_datasets_review_item")),
        sqlite_with_rowid=False,
    )
    op.create_table(
        "datasets_row",
        sa.Column(
            "rev",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=False,
            nullable=False,
        ),
        sa.Column("row_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("row_id", sa.String(length=36), nullable=False),
        sa.Column("digest", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("messages", sa.Text(), nullable=False),
        sa.Column("chosen", sa.Text(), nullable=True),
        sa.Column("rejected", sa.Text(), nullable=True),
        sa.Column("tools", sa.Text(), nullable=True),
        sa.Column("category", sa.Text(), nullable=True),
        sa.Column("origin", sa.String(length=16), nullable=False),
        sa.Column("purpose", sa.String(length=24), nullable=False),
        sa.Column("synthetic", sa.Boolean(), nullable=False),
        sa.Column(
            "teacher_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True
        ),
        sa.Column("written_by", sa.Text(), nullable=True),
        sa.Column("written_at", UtcDateTime(), nullable=True),
        sa.Column(
            "previous_rev", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True
        ),
        sa.Column(
            "import_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True
        ),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["import_key"],
            ["datasets_import.key"],
            name=op.f("fk_datasets_row_import_key_datasets_import"),
        ),
        sa.ForeignKeyConstraint(
            ["teacher_key"],
            ["datasets_teacher.key"],
            name=op.f("fk_datasets_row_teacher_key_datasets_teacher"),
        ),
        sa.PrimaryKeyConstraint("rev", name=op.f("pk_datasets_row")),
    )
    with op.batch_alter_table("datasets_row", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_datasets_row_previous_rev"), ["previous_rev"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_datasets_row_row_id"), ["row_id"], unique=False)

    op.create_table(
        "datasets_run_item",
        sa.Column("run_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("target", sa.Text(), nullable=False),
        sa.Column("state", sa.String(length=8), nullable=False),
        sa.Column("made", sa.Integer(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["run_key"],
            ["datasets_run.key"],
            name=op.f("fk_datasets_run_item_run_key_datasets_run"),
        ),
        sa.PrimaryKeyConstraint("run_key", "position", name=op.f("pk_datasets_run_item")),
        sqlite_with_rowid=False,
    )
    with op.batch_alter_table("datasets_run_item", schema=None) as batch_op:
        batch_op.create_index(
            "ix_datasets_run_item_state", ["run_key", "state", "position"], unique=False
        )

    op.create_table(
        "datasets_review",
        sa.Column(
            "key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column(
            "version_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False
        ),
        sa.Column("rev", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("new_rev", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True),
        sa.Column("decision", sa.String(length=8), nullable=False),
        sa.Column(
            "rubric_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False
        ),
        sa.Column("points", sa.Text(), nullable=False),
        sa.Column("comment", sa.Text(), nullable=False),
        sa.Column("decided_by", sa.Text(), nullable=False),
        sa.Column("decided_at", UtcDateTime(), nullable=False),
        sa.Column("seconds", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["new_rev"], ["datasets_row.rev"], name=op.f("fk_datasets_review_new_rev_datasets_row")
        ),
        sa.ForeignKeyConstraint(
            ["rev"], ["datasets_row.rev"], name=op.f("fk_datasets_review_rev_datasets_row")
        ),
        sa.ForeignKeyConstraint(
            ["rubric_key"],
            ["datasets_rubric.key"],
            name=op.f("fk_datasets_review_rubric_key_datasets_rubric"),
        ),
        sa.ForeignKeyConstraint(
            ["version_key"],
            ["datasets_version.key"],
            name=op.f("fk_datasets_review_version_key_datasets_version"),
        ),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_datasets_review")),
    )
    with op.batch_alter_table("datasets_review", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_datasets_review_new_rev"), ["new_rev"], unique=False)
        batch_op.create_index(batch_op.f("ix_datasets_review_rev"), ["rev"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_datasets_review_version_key"), ["version_key"], unique=False
        )

    op.create_table(
        "datasets_row_passage",
        sa.Column("rev", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column(
            "passage_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["passage_key"],
            ["datasets_passage.key"],
            name=op.f("fk_datasets_row_passage_passage_key_datasets_passage"),
        ),
        sa.ForeignKeyConstraint(
            ["rev"], ["datasets_row.rev"], name=op.f("fk_datasets_row_passage_rev_datasets_row")
        ),
        sa.PrimaryKeyConstraint("rev", "ordinal", name=op.f("pk_datasets_row_passage")),
        sqlite_with_rowid=False,
    )
    with op.batch_alter_table("datasets_row_passage", schema=None) as batch_op:
        batch_op.create_index("ix_datasets_row_passage_passage_key", ["passage_key"], unique=False)

    op.create_table(
        "datasets_sketch",
        sa.Column(
            "rev",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=False,
            nullable=False,
        ),
        sa.Column("numbers", sa.LargeBinary(length=8), nullable=False),
        sa.Column("words", sa.LargeBinary(), nullable=False),
        sa.Column("sketch", sa.LargeBinary(length=128), nullable=False),
        sa.ForeignKeyConstraint(
            ["rev"], ["datasets_row.rev"], name=op.f("fk_datasets_sketch_rev_datasets_row")
        ),
        sa.PrimaryKeyConstraint("rev", name=op.f("pk_datasets_sketch")),
    )
    op.create_table(
        "datasets_support",
        sa.Column(
            "key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("rev", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("result", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("sentence", sa.Text(), nullable=True),
        sa.Column("chunk_id", sa.Text(), nullable=True),
        sa.Column("findings", sa.Text(), nullable=False),
        sa.Column("judge_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True),
        sa.Column("checked_at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["judge_key"],
            ["datasets_teacher.key"],
            name=op.f("fk_datasets_support_judge_key_datasets_teacher"),
        ),
        sa.ForeignKeyConstraint(
            ["rev"], ["datasets_row.rev"], name=op.f("fk_datasets_support_rev_datasets_row")
        ),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_datasets_support")),
    )
    with op.batch_alter_table("datasets_support", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_datasets_support_rev"), ["rev"], unique=False)

    op.create_table(
        "datasets_support_label",
        sa.Column(
            "rev",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=False,
            nullable=False,
        ),
        sa.Column("supported", sa.Boolean(), nullable=False),
        sa.Column("labelled_by", sa.Text(), nullable=False),
        sa.Column("labelled_at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["rev"], ["datasets_row.rev"], name=op.f("fk_datasets_support_label_rev_datasets_row")
        ),
        sa.PrimaryKeyConstraint("rev", name=op.f("pk_datasets_support_label")),
    )
    op.create_table(
        "datasets_text_key",
        sa.Column("key", sa.LargeBinary(length=16), nullable=False),
        sa.Column("rev", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.ForeignKeyConstraint(
            ["rev"], ["datasets_row.rev"], name=op.f("fk_datasets_text_key_rev_datasets_row")
        ),
        sa.PrimaryKeyConstraint("key", "rev", name=op.f("pk_datasets_text_key")),
        sqlite_with_rowid=False,
    )
    with op.batch_alter_table("datasets_text_key", schema=None) as batch_op:
        batch_op.create_index("ix_datasets_text_key_rev", ["rev"], unique=False)

    op.create_table(
        "datasets_member",
        sa.Column(
            "version_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("rev", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("row_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("split", sa.String(length=16), nullable=False),
        sa.Column("placed", sa.Boolean(), nullable=False),
        sa.Column("check_result", sa.String(length=16), nullable=False),
        sa.Column(
            "support_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True
        ),
        sa.Column("review", sa.String(length=16), nullable=False),
        sa.Column(
            "review_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True
        ),
        sa.Column("kept", sa.Boolean(), nullable=False),
        sa.Column("left_out", sa.String(length=32), nullable=True),
        sa.ForeignKeyConstraint(
            ["rev"], ["datasets_row.rev"], name=op.f("fk_datasets_member_rev_datasets_row")
        ),
        sa.ForeignKeyConstraint(
            ["review_key"],
            ["datasets_review.key"],
            name=op.f("fk_datasets_member_review_key_datasets_review"),
        ),
        sa.ForeignKeyConstraint(
            ["support_key"],
            ["datasets_support.key"],
            name=op.f("fk_datasets_member_support_key_datasets_support"),
        ),
        sa.ForeignKeyConstraint(
            ["version_key"],
            ["datasets_version.key"],
            name=op.f("fk_datasets_member_version_key_datasets_version"),
        ),
        sa.PrimaryKeyConstraint("version_key", "position", name=op.f("pk_datasets_member")),
        sa.UniqueConstraint(
            "version_key", "row_key", name=op.f("uq_datasets_member_version_key_row_key")
        ),
        sqlite_with_rowid=False,
    )
    with op.batch_alter_table("datasets_member", schema=None) as batch_op:
        batch_op.create_index("ix_datasets_member_rev", ["rev"], unique=False)

    for statement in _trigger_statements(op.get_bind().dialect.name):
        op.execute(statement)


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        # SQLite drops the triggers together with their tables.
        for name, table, *_ in _RULES:
            op.execute(f"DROP TRIGGER {name} ON {table}")
            op.execute(f"DROP FUNCTION {name}()")
    with op.batch_alter_table("datasets_member", schema=None) as batch_op:
        batch_op.drop_index("ix_datasets_member_rev")

    op.drop_table("datasets_member")
    with op.batch_alter_table("datasets_text_key", schema=None) as batch_op:
        batch_op.drop_index("ix_datasets_text_key_rev")

    op.drop_table("datasets_text_key")
    op.drop_table("datasets_support_label")
    with op.batch_alter_table("datasets_support", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_datasets_support_rev"))

    op.drop_table("datasets_support")
    op.drop_table("datasets_sketch")
    with op.batch_alter_table("datasets_row_passage", schema=None) as batch_op:
        batch_op.drop_index("ix_datasets_row_passage_passage_key")

    op.drop_table("datasets_row_passage")
    with op.batch_alter_table("datasets_review", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_datasets_review_version_key"))
        batch_op.drop_index(batch_op.f("ix_datasets_review_rev"))
        batch_op.drop_index(batch_op.f("ix_datasets_review_new_rev"))

    op.drop_table("datasets_review")
    with op.batch_alter_table("datasets_run_item", schema=None) as batch_op:
        batch_op.drop_index("ix_datasets_run_item_state")

    op.drop_table("datasets_run_item")
    with op.batch_alter_table("datasets_row", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_datasets_row_row_id"))
        batch_op.drop_index(batch_op.f("ix_datasets_row_previous_rev"))

    op.drop_table("datasets_row")
    op.drop_table("datasets_review_item")
    op.drop_table("datasets_import_note")
    op.drop_table("datasets_comparison_item")
    op.drop_table("datasets_use")
    op.drop_table("datasets_split")
    with op.batch_alter_table("datasets_run", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_datasets_run_version_key"))

    op.drop_table("datasets_run")
    with op.batch_alter_table("datasets_review_sample", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_datasets_review_sample_version_key"))

    op.drop_table("datasets_review_sample")
    op.drop_table("datasets_overlap_check")
    with op.batch_alter_table("datasets_overlap", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_datasets_overlap_pair"))

    op.drop_table("datasets_overlap")
    with op.batch_alter_table("datasets_import", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_datasets_import_version_key"))

    op.drop_table("datasets_import")
    op.drop_table("datasets_comparison")
    with op.batch_alter_table("datasets_version", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_datasets_version_digest"))

    op.drop_table("datasets_version")
    with op.batch_alter_table("datasets_test_case", schema=None) as batch_op:
        batch_op.drop_index("ix_datasets_test_case_line_id")

    op.drop_table("datasets_test_case")
    op.drop_table("datasets_teacher")
    op.drop_table("datasets_rubric")
    with op.batch_alter_table("datasets_passage", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_datasets_passage_document_id"))
        batch_op.drop_index(batch_op.f("ix_datasets_passage_chunk_id"))
        batch_op.drop_index(batch_op.f("ix_datasets_passage_chunk_digest"))

    op.drop_table("datasets_passage")
    op.drop_table("datasets_overlap_decision")
    with op.batch_alter_table("datasets_dataset", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_datasets_dataset_project_id"))
        batch_op.drop_index(batch_op.f("ix_datasets_dataset_line_id"))

    op.drop_table("datasets_dataset")
    op.drop_table("datasets_counter")
