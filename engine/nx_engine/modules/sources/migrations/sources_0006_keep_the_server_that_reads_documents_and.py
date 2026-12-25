"""Keep the server that reads documents, and comparisons of readers

Revision: sources_0006
After: sources_0005
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "sources_0006"
down_revision = "sources_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sources_comparison",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("readers", sa.JSON(), nullable=False),
        sa.Column("documents", sa.JSON(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("job_id", sa.Text(), nullable=True),
        sa.Column("made_by", sa.Text(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sources_comparison")),
    )
    with op.batch_alter_table("sources_comparison", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_sources_comparison_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "sources_reader_server",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("address", sa.Text(), nullable=False),
        sa.Column("is_inside", sa.Boolean(), nullable=False),
        sa.Column("rule_id", sa.Text(), nullable=False),
        sa.Column("version", sa.Text(), nullable=False),
        sa.Column("confirmed_by", sa.Text(), nullable=False),
        sa.Column("confirmed_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sources_reader_server")),
    )


def downgrade() -> None:
    op.drop_table("sources_reader_server")
    with op.batch_alter_table("sources_comparison", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_sources_comparison_project_id"))

    op.drop_table("sources_comparison")
