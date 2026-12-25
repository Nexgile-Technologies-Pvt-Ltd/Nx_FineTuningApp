"""Create the launches and runs

Revision: training_0001
After: nothing
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "training_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "training_launches",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("left_out", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_training_launches")),
    )
    with op.batch_alter_table("training_launches", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_training_launches_line_id"), ["line_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_training_launches_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "training_runs",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("launch_id", sa.Text(), nullable=True),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("model_name", sa.Text(), nullable=False),
        sa.Column("run_file", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("code", sa.Text(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("next_step", sa.Text(), nullable=True),
        sa.Column("target_id", sa.Text(), nullable=False),
        sa.Column("parent_run_id", sa.Text(), nullable=True),
        sa.Column("parent_step", sa.BigInteger(), nullable=True),
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.Column("repeats_run_id", sa.Text(), nullable=True),
        sa.Column("base_weights_digest", sa.Text(), nullable=True),
        sa.Column("reservation_id", sa.Text(), nullable=True),
        sa.Column("result_files", sa.JSON(), nullable=False),
        sa.Column("sample", sa.Boolean(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("started_at", UtcDateTime(), nullable=True),
        sa.Column("ended_at", UtcDateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["launch_id"],
            ["training_launches.id"],
            name=op.f("fk_training_runs_launch_id_training_launches"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_training_runs")),
    )
    with op.batch_alter_table("training_runs", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_training_runs_digest"), ["digest"], unique=False)
        batch_op.create_index(batch_op.f("ix_training_runs_launch_id"), ["launch_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_training_runs_line_id"), ["line_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_training_runs_project_id"), ["project_id"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_training_runs_state"), ["state"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("training_runs", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_training_runs_state"))
        batch_op.drop_index(batch_op.f("ix_training_runs_project_id"))
        batch_op.drop_index(batch_op.f("ix_training_runs_line_id"))
        batch_op.drop_index(batch_op.f("ix_training_runs_launch_id"))
        batch_op.drop_index(batch_op.f("ix_training_runs_digest"))

    op.drop_table("training_runs")
    with op.batch_alter_table("training_launches", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_training_launches_project_id"))
        batch_op.drop_index(batch_op.f("ix_training_launches_line_id"))

    op.drop_table("training_launches")
