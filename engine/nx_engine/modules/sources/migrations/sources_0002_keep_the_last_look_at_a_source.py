"""Keep the last look at a source

Revision: sources_0002
After: sources_0001
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "sources_0002"
down_revision = "sources_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sources_preview",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("job_id", sa.Text(), nullable=True),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("started_at", UtcDateTime(), nullable=False),
        sa.Column("finished_at", UtcDateTime(), nullable=True),
        sa.Column("found", sa.BigInteger(), nullable=False),
        sa.Column("listing_digest", sa.Text(), nullable=True),
        sa.Column("sample", sa.JSON(), nullable=False),
        sa.Column("reasons", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("error_next_step", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sources_preview")),
    )
    with op.batch_alter_table("sources_preview", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_sources_preview_source_id"), ["source_id"], unique=False
        )

    with op.batch_alter_table("sources_source", schema=None) as batch_op:
        batch_op.add_column(sa.Column("sync_job_id", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("sources_source", schema=None) as batch_op:
        batch_op.drop_column("sync_job_id")

    with op.batch_alter_table("sources_preview", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_sources_preview_source_id"))

    op.drop_table("sources_preview")
