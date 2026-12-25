"""Changes that a person makes to chunks, and pairs that were looked at again

Revision: curation_0009
After: curation_0008
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "curation_0009"
down_revision = "curation_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "curation_chunk_edits",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("document_version", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("before", sa.JSON(), nullable=False),
        sa.Column("after", sa.JSON(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("made_by", sa.Text(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.Column("ended_by", sa.Text(), nullable=True),
        sa.Column("ended_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_curation_chunk_edits")),
    )
    with op.batch_alter_table("curation_chunk_edits", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_chunk_edits_document_id"), ["document_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_curation_chunk_edits_project_id_state"),
            ["project_id", "state"],
            unique=False,
        )

    op.create_table(
        "curation_pair_checks",
        sa.Column("row_id", sa.Text(), nullable=False),
        sa.Column("content_digest", sa.Text(), nullable=False),
        sa.Column("chunk_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("checked_by", sa.Text(), nullable=False),
        sa.Column("checked_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint(
            "row_id", "content_digest", "chunk_id", name=op.f("pk_curation_pair_checks")
        ),
    )
    with op.batch_alter_table("curation_pair_checks", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_pair_checks_project_id"), ["project_id"], unique=False
        )

    with op.batch_alter_table("curation_chunks", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("part", sa.BigInteger(), server_default=sa.text("0"), nullable=False)
        )
        batch_op.add_column(
            sa.Column("in_use", sa.Boolean(), server_default=sa.true(), nullable=False)
        )
        batch_op.add_column(sa.Column("edit_id", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("origins", sa.JSON(none_as_null=True), nullable=True))
        batch_op.add_column(sa.Column("places", sa.JSON(none_as_null=True), nullable=True))
        batch_op.add_column(
            sa.Column("added", sa.Boolean(), server_default=sa.false(), nullable=False)
        )
        batch_op.drop_constraint(batch_op.f("uq_curation_chunks_cut_id_ordinal"), type_="unique")
        batch_op.create_index(
            batch_op.f("ix_curation_chunks_cut_id_ordinal_part"),
            ["cut_id", "ordinal", "part"],
            unique=False,
        )

    with op.batch_alter_table("curation_cuts", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("edit_count", sa.BigInteger(), server_default=sa.text("0"), nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("curation_cuts", schema=None) as batch_op:
        batch_op.drop_column("edit_count")

    with op.batch_alter_table("curation_chunks", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_chunks_cut_id_ordinal_part"))
        batch_op.create_unique_constraint(
            batch_op.f("uq_curation_chunks_cut_id_ordinal"), ["cut_id", "ordinal"]
        )
        batch_op.drop_column("added")
        batch_op.drop_column("places")
        batch_op.drop_column("origins")
        batch_op.drop_column("edit_id")
        batch_op.drop_column("in_use")
        batch_op.drop_column("part")

    with op.batch_alter_table("curation_pair_checks", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_pair_checks_project_id"))

    op.drop_table("curation_pair_checks")
    with op.batch_alter_table("curation_chunk_edits", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_chunk_edits_project_id_state"))
        batch_op.drop_index(batch_op.f("ix_curation_chunk_edits_document_id"))

    op.drop_table("curation_chunk_edits")
