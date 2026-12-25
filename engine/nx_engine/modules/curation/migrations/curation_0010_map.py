"""The concept map: terms, names, links and their passages

Revision: curation_0010
After: curation_0009
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "curation_0010"
down_revision = "curation_0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "curation_map_entries",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("term_id", sa.Text(), nullable=True),
        sa.Column("link_kind", sa.Text(), nullable=True),
        sa.Column("target_id", sa.Text(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("folded", sa.Text(), nullable=False),
        sa.Column("language", sa.Text(), nullable=True),
        sa.Column("role", sa.Text(), nullable=True),
        sa.Column("definition", sa.Text(), nullable=False),
        sa.Column("identifier", sa.Text(), nullable=True),
        sa.Column("file_digest", sa.Text(), nullable=True),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("source_name", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("confidence", sa.Double(), nullable=True),
        sa.Column("found", sa.BigInteger(), nullable=False),
        sa.Column("asked", sa.BigInteger(), nullable=False),
        sa.Column("places", sa.BigInteger(), nullable=True),
        sa.Column("rank", sa.Text(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.Column("decided_by", sa.Text(), nullable=True),
        sa.Column("decided_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_curation_map_entries")),
    )
    with op.batch_alter_table("curation_map_entries", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_map_entries_project_id_folded"),
            ["project_id", "folded"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_curation_map_entries_project_id_rank"),
            ["project_id", "rank"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_curation_map_entries_project_id_state_rank"),
            ["project_id", "state", "rank"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_curation_map_entries_target_id"), ["target_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_curation_map_entries_term_id"), ["term_id"], unique=False
        )

    op.create_table(
        "curation_map_passages",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("entry_id", sa.Text(), nullable=False),
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("chunk_id", sa.Text(), nullable=False),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("gone", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_curation_map_passages")),
    )
    with op.batch_alter_table("curation_map_passages", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_map_passages_entry_id"), ["entry_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_curation_map_passages_project_id_document_id"),
            ["project_id", "document_id"],
            unique=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("curation_map_passages", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_map_passages_project_id_document_id"))
        batch_op.drop_index(batch_op.f("ix_curation_map_passages_entry_id"))

    op.drop_table("curation_map_passages")
    with op.batch_alter_table("curation_map_entries", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_map_entries_term_id"))
        batch_op.drop_index(batch_op.f("ix_curation_map_entries_target_id"))
        batch_op.drop_index(batch_op.f("ix_curation_map_entries_project_id_state_rank"))
        batch_op.drop_index(batch_op.f("ix_curation_map_entries_project_id_rank"))
        batch_op.drop_index(batch_op.f("ix_curation_map_entries_project_id_folded"))

    op.drop_table("curation_map_entries")
