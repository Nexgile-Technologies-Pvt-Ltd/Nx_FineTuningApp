"""Create the first tables of sources

Revision: sources_0001
After: nothing
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "sources_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sources_document",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("archive_id", sa.Text(), nullable=True),
        sa.Column("is_archive", sa.Boolean(), nullable=False),
        sa.Column("item_id", sa.Text(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("path_key", sa.Text(), nullable=False),
        sa.Column("folder", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("name_key", sa.Text(), nullable=False),
        sa.Column("media_type", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=True),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.Column("source_version", sa.Text(), nullable=True),
        sa.Column("source_version_label", sa.Text(), nullable=True),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("author", sa.Text(), nullable=True),
        sa.Column("created_at", UtcDateTime(), nullable=True),
        sa.Column("modified_at", UtcDateTime(), nullable=True),
        sa.Column("first_seen_at", UtcDateTime(), nullable=False),
        sa.Column("last_seen_at", UtcDateTime(), nullable=False),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("state_code", sa.Text(), nullable=True),
        sa.Column("state_reason", sa.Text(), nullable=True),
        sa.Column("state_next_step", sa.Text(), nullable=True),
        sa.Column("page_count", sa.BigInteger(), nullable=True),
        sa.Column("confidence", sa.Double(), nullable=True),
        sa.Column("corrected", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sources_document")),
    )
    with op.batch_alter_table("sources_document", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_sources_document_archive_id"), ["archive_id"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_sources_document_digest"), ["digest"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_sources_document_project_id_state"),
            ["project_id", "state"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_sources_document_source_id_item_id"),
            ["source_id", "item_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_sources_document_source_id_path_key"),
            ["source_id", "path_key"],
            unique=False,
        )

    op.create_table(
        "sources_reading",
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("settings_key", sa.Text(), nullable=False),
        sa.Column("parser", sa.Text(), nullable=False),
        sa.Column("text_digest", sa.Text(), nullable=True),
        sa.Column("page_count", sa.BigInteger(), nullable=True),
        sa.Column("confidence", sa.Double(), nullable=True),
        sa.Column("problem", sa.JSON(), nullable=True),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.Column("seconds", sa.Double(), nullable=False),
        sa.PrimaryKeyConstraint("digest", "settings_key", name=op.f("pk_sources_reading")),
    )
    op.create_table(
        "sources_source",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("rules", sa.JSON(), nullable=False),
        sa.Column("reading", sa.JSON(), nullable=False),
        sa.Column("schedule", sa.JSON(), nullable=False),
        sa.Column("next_sync_at", UtcDateTime(), nullable=True),
        sa.Column("question", sa.JSON(), nullable=True),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("updated_at", UtcDateTime(), nullable=False),
        sa.Column("removed_at", UtcDateTime(), nullable=True),
        sa.Column("marker", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sources_source")),
    )
    with op.batch_alter_table("sources_source", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_sources_source_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "sources_sync",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("trigger", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("started_at", UtcDateTime(), nullable=False),
        sa.Column("finished_at", UtcDateTime(), nullable=True),
        sa.Column("counts", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("error_next_step", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sources_sync")),
    )
    with op.batch_alter_table("sources_sync", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_sources_sync_source_id"), ["source_id"], unique=False)

    op.create_table(
        "sources_sync_entry",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("sync_id", sa.Text(), nullable=False),
        sa.Column("document_id", sa.Text(), nullable=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("previous_path", sa.Text(), nullable=True),
        sa.Column("code", sa.Text(), nullable=True),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("next_step", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sources_sync_entry")),
    )
    with op.batch_alter_table("sources_sync_entry", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_sources_sync_entry_sync_id_kind_code"),
            ["sync_id", "kind", "code"],
            unique=False,
        )

    op.create_table(
        "sources_upload",
        sa.Column("batch_id", sa.Text(), nullable=False),
        sa.Column("path_key", sa.Text(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("modified_at", UtcDateTime(), nullable=True),
        sa.Column("uploaded_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("batch_id", "path_key", name=op.f("pk_sources_upload")),
    )
    op.create_table(
        "sources_version",
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("version", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("media_type", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("source_version_label", sa.Text(), nullable=True),
        sa.Column("modified_at", UtcDateTime(), nullable=True),
        sa.Column("stored_at", UtcDateTime(), nullable=False),
        sa.Column("text_digest", sa.Text(), nullable=True),
        sa.Column("page_count", sa.BigInteger(), nullable=True),
        sa.Column("confidence", sa.Double(), nullable=True),
        sa.Column("corrected", sa.Boolean(), nullable=False),
        sa.Column("ready_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("document_id", "version", name=op.f("pk_sources_version")),
    )
    with op.batch_alter_table("sources_version", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_sources_version_digest"), ["digest"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("sources_version", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_sources_version_digest"))

    op.drop_table("sources_version")
    op.drop_table("sources_upload")
    with op.batch_alter_table("sources_sync_entry", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_sources_sync_entry_sync_id_kind_code"))

    op.drop_table("sources_sync_entry")
    with op.batch_alter_table("sources_sync", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_sources_sync_source_id"))

    op.drop_table("sources_sync")
    with op.batch_alter_table("sources_source", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_sources_source_project_id"))

    op.drop_table("sources_source")
    op.drop_table("sources_reading")
    with op.batch_alter_table("sources_document", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_sources_document_source_id_path_key"))
        batch_op.drop_index(batch_op.f("ix_sources_document_source_id_item_id"))
        batch_op.drop_index(batch_op.f("ix_sources_document_project_id_state"))
        batch_op.drop_index(batch_op.f("ix_sources_document_digest"))
        batch_op.drop_index(batch_op.f("ix_sources_document_archive_id"))

    op.drop_table("sources_document")
