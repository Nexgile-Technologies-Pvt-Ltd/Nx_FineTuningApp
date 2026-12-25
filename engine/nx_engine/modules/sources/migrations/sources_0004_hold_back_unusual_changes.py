"""Hold back unusual changes

Revision: sources_0004
After: sources_0003
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "sources_0004"
down_revision = "sources_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sources_held",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("sync_id", sa.Text(), nullable=False),
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("previous_version", sa.BigInteger(), nullable=True),
        sa.Column("reasons", sa.JSON(), nullable=False),
        sa.Column("changed_by", sa.Text(), nullable=True),
        sa.Column("changed_by_name", sa.Text(), nullable=True),
        sa.Column("share_left", sa.Double(), nullable=True),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("held_at", UtcDateTime(), nullable=False),
        sa.Column("decided_at", UtcDateTime(), nullable=True),
        sa.Column("decided_by", sa.Text(), nullable=True),
        sa.Column("decision_reason", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sources_held")),
    )
    with op.batch_alter_table("sources_held", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_sources_held_document_id_version"),
            ["document_id", "version"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_sources_held_project_id_state"), ["project_id", "state"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_sources_held_source_id_digest"), ["source_id", "digest"], unique=False
        )

    with op.batch_alter_table("sources_document", schema=None) as batch_op:
        batch_op.add_column(sa.Column("held_version", sa.BigInteger(), nullable=True))

    with op.batch_alter_table("sources_source", schema=None) as batch_op:
        batch_op.add_column(sa.Column("holding", sa.JSON(), server_default="{}", nullable=False))

    with op.batch_alter_table("sources_sync", schema=None) as batch_op:
        batch_op.add_column(sa.Column("activity", sa.JSON(), nullable=True))

    with op.batch_alter_table("sources_version", schema=None) as batch_op:
        batch_op.add_column(sa.Column("changed_by", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("changed_by_name", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("sources_version", schema=None) as batch_op:
        batch_op.drop_column("changed_by_name")
        batch_op.drop_column("changed_by")

    with op.batch_alter_table("sources_sync", schema=None) as batch_op:
        batch_op.drop_column("activity")

    with op.batch_alter_table("sources_source", schema=None) as batch_op:
        batch_op.drop_column("holding")

    with op.batch_alter_table("sources_document", schema=None) as batch_op:
        batch_op.drop_column("held_version")

    with op.batch_alter_table("sources_held", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_sources_held_source_id_digest"))
        batch_op.drop_index(batch_op.f("ix_sources_held_project_id_state"))
        batch_op.drop_index(batch_op.f("ix_sources_held_document_id_version"))

    op.drop_table("sources_held")
