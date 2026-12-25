"""Keep the files of each project apart on a team server

Revision: core_0008
After: core_0007

All files that are there belong to no project, and stay where they are.
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "core_0008"
down_revision = "core_0007"
branch_labels = None
depends_on = None

FILES = """
INSERT INTO core_files_new (digest, kind, size, stored_at, unused_since, state)
SELECT digest, kind, size, stored_at, unused_since, state FROM core_files
"""
USES = """
INSERT INTO core_file_uses_new (digest, object_type, object_id, label, file_name, since)
SELECT digest, object_type, object_id, label, file_name, since FROM core_file_uses
"""


def _project() -> sa.Column[str]:
    return sa.Column("project_id", sa.Text(), server_default="shared", nullable=False)


def upgrade() -> None:
    if op.get_context().dialect.name == "sqlite":
        _make_again()
        return
    op.drop_constraint(op.f("fk_core_file_uses_digest_core_files"), "core_file_uses")
    for table, key in (
        ("core_files", ["project_id", "digest"]),
        ("core_file_uses", ["project_id", "digest", "object_type", "object_id"]),
    ):
        op.add_column(table, _project())
        op.drop_constraint(op.f(f"pk_{table}"), table)
        op.create_primary_key(op.f(f"pk_{table}"), table, key)
    op.create_foreign_key(
        op.f("fk_core_file_uses_project_id_digest_core_files"),
        "core_file_uses",
        "core_files",
        ["project_id", "digest"],
        ["project_id", "digest"],
        ondelete="CASCADE",
    )


def _make_again() -> None:
    """SQLite cannot change the key of a table: https://www.sqlite.org/lang_altertable.html."""
    op.create_table(
        "core_files_new",
        _project(),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("stored_at", UtcDateTime(), nullable=False),
        sa.Column("unused_since", UtcDateTime(), nullable=True),
        sa.Column("state", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("project_id", "digest", name=op.f("pk_core_files")),
    )
    op.create_table(
        "core_file_uses_new",
        _project(),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("object_type", sa.Text(), nullable=False),
        sa.Column("object_id", sa.Text(), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("file_name", sa.Text(), nullable=True),
        sa.Column("since", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id", "digest"],
            ["core_files_new.project_id", "core_files_new.digest"],
            name=op.f("fk_core_file_uses_project_id_digest_core_files"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "project_id", "digest", "object_type", "object_id", name=op.f("pk_core_file_uses")
        ),
    )
    op.execute(FILES)
    op.execute(USES)
    # First the table that points to the other one, so that no row of it goes away with the files.
    op.drop_table("core_file_uses")
    op.drop_table("core_files")
    op.rename_table("core_files_new", "core_files")
    op.rename_table("core_file_uses_new", "core_file_uses")
    op.create_index(
        op.f("ix_core_file_uses_object_type_object_id"),
        "core_file_uses",
        ["object_type", "object_id"],
    )


def downgrade() -> None:
    raise NotImplementedError(
        "Two projects may hold the same file, each with its own key. Restore a backup instead."
    )
