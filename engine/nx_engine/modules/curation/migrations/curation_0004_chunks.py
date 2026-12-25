"""Tables for chunks, and for the datasets that use them

Revision: curation_0004
After: curation_0003
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "curation_0004"
down_revision = "curation_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "curation_chunk_sets",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("number", sa.BigInteger(), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("settings_version", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("finished_at", UtcDateTime(), nullable=True),
        sa.Column("sizes", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_curation_chunk_sets")),
        sa.UniqueConstraint(
            "project_id",
            "settings_version",
            name=op.f("uq_curation_chunk_sets_project_id_settings_version"),
        ),
    )
    op.create_table(
        "curation_chunks",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("cut_id", sa.Text(), nullable=False),
        sa.Column("ordinal", sa.BigInteger(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("start", sa.BigInteger(), nullable=False),
        sa.Column("end", sa.BigInteger(), nullable=False),
        sa.Column("first_page", sa.BigInteger(), nullable=True),
        sa.Column("last_page", sa.BigInteger(), nullable=True),
        sa.Column("token_count", sa.BigInteger(), nullable=False),
        sa.Column("heading_path", sa.JSON(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("repeated_chars", sa.BigInteger(), nullable=False),
        sa.Column("language", sa.Text(), nullable=True),
        sa.Column("redactions", sa.JSON(), nullable=False),
        sa.Column("harmed", sa.Boolean(), nullable=False),
        sa.Column("unchecked", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_curation_chunks")),
        sa.UniqueConstraint("cut_id", "ordinal", name=op.f("uq_curation_chunks_cut_id_ordinal")),
    )
    op.create_table(
        "curation_cuts",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("chunk_set_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("document_version", sa.BigInteger(), nullable=False),
        sa.Column("document_name", sa.Text(), nullable=False),
        sa.Column("redaction_version", sa.Text(), nullable=False),
        sa.Column("category_id", sa.Text(), nullable=False),
        sa.Column("category_name", sa.Text(), nullable=False),
        sa.Column("current", sa.Boolean(), nullable=False),
        sa.Column("no_headings", sa.Boolean(), nullable=False),
        sa.Column("chunk_count", sa.BigInteger(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_curation_cuts")),
    )
    with op.batch_alter_table("curation_cuts", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_cuts_chunk_set_id_current_document_id"),
            ["chunk_set_id", "current", "document_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_curation_cuts_document_id"), ["document_id"], unique=False
        )

    op.create_table(
        "curation_dataset_chunks",
        sa.Column("dataset_version_id", sa.Text(), nullable=False),
        sa.Column("chunk_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint(
            "dataset_version_id", "chunk_id", name=op.f("pk_curation_dataset_chunks")
        ),
    )
    with op.batch_alter_table("curation_dataset_chunks", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_dataset_chunks_chunk_id"), ["chunk_id"], unique=False
        )

    op.create_table(
        "curation_dataset_uses",
        sa.Column("dataset_version_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("dataset_name", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("dataset_version_id", name=op.f("pk_curation_dataset_uses")),
    )
    with op.batch_alter_table("curation_dataset_uses", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_dataset_uses_project_id"), ["project_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("curation_dataset_uses", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_dataset_uses_project_id"))

    op.drop_table("curation_dataset_uses")
    with op.batch_alter_table("curation_dataset_chunks", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_dataset_chunks_chunk_id"))

    op.drop_table("curation_dataset_chunks")
    with op.batch_alter_table("curation_cuts", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_cuts_document_id"))
        batch_op.drop_index(batch_op.f("ix_curation_cuts_chunk_set_id_current_document_id"))

    op.drop_table("curation_cuts")
    op.drop_table("curation_chunks")
    op.drop_table("curation_chunk_sets")
