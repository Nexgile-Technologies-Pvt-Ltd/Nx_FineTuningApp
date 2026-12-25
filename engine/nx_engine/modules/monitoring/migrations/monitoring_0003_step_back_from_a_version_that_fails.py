"""step_back_from_a_version_that_fails

Revision: monitoring_0003
After: monitoring_0002
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "monitoring_0003"
down_revision = "monitoring_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "monitoring_back_steps",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("step_back_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("version_name", sa.Text(), nullable=False),
        sa.Column("rule", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("cause", sa.Text(), nullable=False),
        sa.Column("cause_detail", sa.Text(), nullable=False),
        sa.Column("way", sa.Text(), nullable=False),
        sa.Column("to_name", sa.Text(), nullable=False),
        sa.Column("to_version_id", sa.Text(), nullable=True),
        sa.Column("to_model_ids", sa.JSON(), nullable=False),
        sa.Column("passed_over", sa.Text(), nullable=True),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("problem", sa.Text(), nullable=True),
        sa.Column("switch_id", sa.Text(), nullable=True),
        sa.Column("started_at", UtcDateTime(), nullable=False),
        sa.Column("ended_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_monitoring_back_steps")),
    )
    with op.batch_alter_table("monitoring_back_steps", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_monitoring_back_steps_line_id"), ["line_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_monitoring_back_steps_step_back_id"), ["step_back_id"], unique=False
        )

    op.create_table(
        "monitoring_step_back_rules",
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("line_id", name=op.f("pk_monitoring_step_back_rules")),
    )
    op.create_table(
        "monitoring_step_backs",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("live_version_id", sa.Text(), nullable=True),
        sa.Column("opened_at", UtcDateTime(), nullable=False),
        sa.Column("closed_at", UtcDateTime(), nullable=True),
        sa.Column("closed_by", sa.Text(), nullable=True),
        sa.Column("close_reason", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_monitoring_step_backs")),
    )
    with op.batch_alter_table("monitoring_step_backs", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_monitoring_step_backs_line_id"), ["line_id"], unique=False
        )
        batch_op.create_index(
            "uq_monitoring_step_backs_open",
            ["line_id"],
            unique=True,
            sqlite_where=sa.text("closed_at IS NULL"),
            postgresql_where=sa.text("closed_at IS NULL"),
        )


def downgrade() -> None:
    with op.batch_alter_table("monitoring_step_backs", schema=None) as batch_op:
        batch_op.drop_index(
            "uq_monitoring_step_backs_open",
            sqlite_where=sa.text("closed_at IS NULL"),
            postgresql_where=sa.text("closed_at IS NULL"),
        )
        batch_op.drop_index(batch_op.f("ix_monitoring_step_backs_line_id"))

    op.drop_table("monitoring_step_backs")
    op.drop_table("monitoring_step_back_rules")
    with op.batch_alter_table("monitoring_back_steps", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_monitoring_back_steps_step_back_id"))
        batch_op.drop_index(batch_op.f("ix_monitoring_back_steps_line_id"))

    op.drop_table("monitoring_back_steps")
