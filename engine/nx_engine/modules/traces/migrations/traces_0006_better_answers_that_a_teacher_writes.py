"""Better answers that a teacher writes

Revision: traces_0006
After: traces_0005
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "traces_0006"
down_revision = "traces_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "traces_rewrite",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("teacher_id", sa.Text(), nullable=False),
        sa.Column("judge_id", sa.Text(), nullable=True),
        sa.Column("wishes", sa.Text(), nullable=False),
        sa.Column("trace_ids", sa.JSON(), nullable=False),
        sa.Column("done", sa.BigInteger(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("problem", sa.Text(), nullable=True),
        sa.Column("next_step", sa.Text(), nullable=True),
        sa.Column("counts", sa.JSON(), nullable=False),
        sa.Column("cost_micros", sa.BigInteger(), nullable=True),
        sa.Column("currency", sa.Text(), nullable=False),
        sa.Column("job_id", sa.Text(), nullable=True),
        sa.Column("made_by", sa.Text(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.Column("done_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_traces_rewrite")),
    )
    with op.batch_alter_table("traces_rewrite", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_traces_rewrite_project_id"), ["project_id"], unique=False
        )

    with op.batch_alter_table("traces_better", schema=None) as batch_op:
        batch_op.add_column(sa.Column("rewrite_id", sa.Text(), nullable=True))
        batch_op.create_index(
            batch_op.f("ix_traces_better_rewrite_id"), ["rewrite_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("traces_better", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_traces_better_rewrite_id"))
        batch_op.drop_column("rewrite_id")

    with op.batch_alter_table("traces_rewrite", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_traces_rewrite_project_id"))

    op.drop_table("traces_rewrite")
