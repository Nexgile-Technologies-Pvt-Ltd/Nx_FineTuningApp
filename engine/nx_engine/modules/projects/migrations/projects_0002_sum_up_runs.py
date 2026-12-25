"""Sum up the entries of each run, and remember when the app was open.

The module was never switched on before this version, so there are no older entries to sum up.

Revision: projects_0002
After: projects_0001
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "projects_0002"
down_revision = "projects_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "projects_sessions",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("opened_at", UtcDateTime(), nullable=False),
        sa.Column("closed_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_projects_sessions")),
    )
    op.create_table(
        "projects_runs",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=True),
        sa.Column("stage", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("trigger_kind", sa.Text(), nullable=False),
        sa.Column("trigger_name", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("job_id", sa.Text(), nullable=True),
        sa.Column("result_path", sa.Text(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("started_at", UtcDateTime(), nullable=False),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.Column("ended_at", UtcDateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["line_id"],
            ["projects_lines.id"],
            name=op.f("fk_projects_runs_line_id_projects_lines"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_projects_runs")),
        sa.UniqueConstraint("line_id", "run_id", name=op.f("uq_projects_runs_line_id_run_id")),
    )
    with op.batch_alter_table("projects_runs", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_projects_runs_line_id_id"), ["line_id", "id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_projects_runs_line_id_outcome_id"),
            ["line_id", "outcome", "id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_projects_runs_line_id_stage_id"),
            ["line_id", "stage", "id"],
            unique=False,
        )
        batch_op.create_index(batch_op.f("ix_projects_runs_outcome"), ["outcome"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("projects_runs", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_projects_runs_outcome"))
        batch_op.drop_index(batch_op.f("ix_projects_runs_line_id_stage_id"))
        batch_op.drop_index(batch_op.f("ix_projects_runs_line_id_outcome_id"))
        batch_op.drop_index(batch_op.f("ix_projects_runs_line_id_id"))

    op.drop_table("projects_runs")
    op.drop_table("projects_sessions")
