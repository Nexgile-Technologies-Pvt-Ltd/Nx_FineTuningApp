"""did a theme get smaller

Revision: traces_0008
After: traces_0007
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "traces_0008"
down_revision = "traces_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "traces_follow_up",
        sa.Column("grouping_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("problem", sa.Text(), nullable=True),
        sa.Column("next_step", sa.Text(), nullable=True),
        sa.Column("done", sa.BigInteger(), nullable=False),
        sa.Column("total", sa.BigInteger(), nullable=False),
        sa.Column("counts", sa.JSON(), nullable=False),
        sa.Column("counted_at", UtcDateTime(), nullable=True),
        sa.Column("job_id", sa.Text(), nullable=True),
        sa.Column("made_by", sa.Text(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("grouping_id", name=op.f("pk_traces_follow_up")),
    )
    with op.batch_alter_table("traces_follow_up", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_traces_follow_up_project_id"), ["project_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("traces_follow_up", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_traces_follow_up_project_id"))

    op.drop_table("traces_follow_up")
