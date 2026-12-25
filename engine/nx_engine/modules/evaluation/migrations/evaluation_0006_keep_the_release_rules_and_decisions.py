"""Keep the rules for a release, and every decision that was made with them.

Revision: evaluation_0006
After: evaluation_0005
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "evaluation_0006"
down_revision = "evaluation_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "evaluation_gates",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("decided_at", UtcDateTime(), nullable=False),
        sa.Column("inputs", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("next_step", sa.Text(), nullable=False),
        sa.Column("rules", sa.JSON(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=True),
        sa.Column("safety_run_id", sa.Text(), nullable=True),
        sa.Column("test_set_id", sa.Text(), nullable=True),
        sa.Column("test_set_version", sa.BigInteger(), nullable=True),
        sa.Column("policy_version", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evaluation_gates")),
    )
    with op.batch_alter_table("evaluation_gates", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_evaluation_gates_line_id"), ["line_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_evaluation_gates_version_id"), ["version_id"], unique=False
        )

    op.create_table(
        "evaluation_policies",
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("number", sa.BigInteger(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("policy", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("line_id", "number", name=op.f("pk_evaluation_policies")),
    )


def downgrade() -> None:
    op.drop_table("evaluation_policies")
    with op.batch_alter_table("evaluation_gates", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_evaluation_gates_version_id"))
        batch_op.drop_index(batch_op.f("ix_evaluation_gates_line_id"))

    op.drop_table("evaluation_gates")
