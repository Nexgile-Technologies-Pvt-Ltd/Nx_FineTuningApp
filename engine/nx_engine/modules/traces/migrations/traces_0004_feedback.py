"""Feedback, better answers and who sends them

Revision: traces_0004
After: traces_0003
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "traces_0004"
down_revision = "traces_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "traces_better",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("trace_id", sa.Text(), nullable=False),
        sa.Column("writer", sa.Text(), nullable=False),
        sa.Column("written_by", sa.Text(), nullable=False),
        sa.Column("giver", sa.Text(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("teacher", sa.JSON(), nullable=True),
        sa.Column("judge", sa.JSON(), nullable=True),
        sa.Column("is_worse", sa.Boolean(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.Column("decided_by", sa.Text(), nullable=True),
        sa.Column("decided_at", UtcDateTime(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("dataset_version_id", sa.Text(), nullable=True),
        sa.Column("dataset_name", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_traces_better")),
    )
    with op.batch_alter_table("traces_better", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_traces_better_dataset_version_id"), ["dataset_version_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_traces_better_project_id_state_made_at"),
            ["project_id", "state", "made_at"],
            unique=False,
        )
        batch_op.create_index(batch_op.f("ix_traces_better_trace_id"), ["trace_id"], unique=False)

    op.create_table(
        "traces_feedback",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("trace_id", sa.Text(), nullable=False),
        sa.Column("giver", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("score", sa.Double(), nullable=True),
        sa.Column("at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_traces_feedback")),
        sa.UniqueConstraint("trace_id", "giver", name=op.f("uq_traces_feedback_trace_id_giver")),
    )
    with op.batch_alter_table("traces_feedback", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_traces_feedback_project_id_giver_at"),
            ["project_id", "giver", "at"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_traces_feedback_project_id_key_at"),
            ["project_id", "key", "at"],
            unique=False,
        )

    op.create_table(
        "traces_feedback_sender",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("is_key", sa.Boolean(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("first_at", UtcDateTime(), nullable=False),
        sa.Column("unusual", sa.Text(), nullable=True),
        sa.Column("unusual_at", UtcDateTime(), nullable=True),
        sa.Column("counts", sa.Boolean(), nullable=True),
        sa.Column("decided_by", sa.Text(), nullable=True),
        sa.Column("decided_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("project_id", "digest", name=op.f("pk_traces_feedback_sender")),
    )
    with op.batch_alter_table("traces_trace", schema=None) as batch_op:
        batch_op.add_column(sa.Column("opinion", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("opinion_by", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("opinion_at", UtcDateTime(), nullable=True))
        batch_op.create_index(
            batch_op.f("ix_traces_trace_external_id"), ["external_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("traces_trace", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_traces_trace_external_id"))
        batch_op.drop_column("opinion_at")
        batch_op.drop_column("opinion_by")
        batch_op.drop_column("opinion")

    op.drop_table("traces_feedback_sender")
    with op.batch_alter_table("traces_feedback", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_traces_feedback_project_id_key_at"))
        batch_op.drop_index(batch_op.f("ix_traces_feedback_project_id_giver_at"))

    op.drop_table("traces_feedback")
    with op.batch_alter_table("traces_better", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_traces_better_trace_id"))
        batch_op.drop_index(batch_op.f("ix_traces_better_project_id_state_made_at"))
        batch_op.drop_index(batch_op.f("ix_traces_better_dataset_version_id"))

    op.drop_table("traces_better")
