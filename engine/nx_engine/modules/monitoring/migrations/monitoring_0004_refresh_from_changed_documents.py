"""refresh_from_changed_documents

Revision: monitoring_0004
After: monitoring_0003
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "monitoring_0004"
down_revision = "monitoring_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "monitoring_refresh_lines",
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=True),
        sa.Column("allowed_by", sa.JSON(), nullable=True),
        sa.Column("handled", sa.JSON(), nullable=False),
        sa.Column("handled_check", sa.Text(), nullable=True),
        sa.Column("changed_since", UtcDateTime(), nullable=True),
        sa.Column("changed_count", sa.BigInteger(), nullable=False),
        sa.Column("looked_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("line_id", name=op.f("pk_monitoring_refresh_lines")),
    )
    op.create_table(
        "monitoring_refresh_notes",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("refresh_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("at", UtcDateTime(), nullable=False),
        sa.Column("step", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_monitoring_refresh_notes")),
    )
    with op.batch_alter_table("monitoring_refresh_notes", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_monitoring_refresh_notes_line_id"), ["line_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_monitoring_refresh_notes_refresh_id"), ["refresh_id"], unique=False
        )

    op.create_table(
        "monitoring_refreshes",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("trigger", sa.Text(), nullable=False),
        sa.Column("trigger_detail", sa.Text(), nullable=False),
        sa.Column("started_by", sa.JSON(), nullable=False),
        sa.Column("from_version_id", sa.Text(), nullable=False),
        sa.Column("from_version_name", sa.Text(), nullable=False),
        sa.Column("from_the_start", sa.Boolean(), nullable=False),
        sa.Column("without", sa.JSON(), nullable=False),
        sa.Column("keep_percent", sa.BigInteger(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("step", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("next_step", sa.Text(), nullable=True),
        sa.Column("screen_path", sa.Text(), nullable=True),
        sa.Column("can_go_on", sa.Boolean(), nullable=False),
        sa.Column("may_go_on", sa.Boolean(), nullable=False),
        sa.Column("tries", sa.BigInteger(), nullable=False),
        sa.Column("next_at", UtcDateTime(), nullable=True),
        sa.Column("gate_id", sa.Text(), nullable=True),
        sa.Column("work_id", sa.Text(), nullable=True),
        sa.Column("dataset_version_id", sa.Text(), nullable=True),
        sa.Column("has_rows", sa.Boolean(), nullable=False),
        sa.Column("was_checked", sa.Boolean(), nullable=False),
        sa.Column("goes_on", sa.Boolean(), nullable=True),
        sa.Column("run_id", sa.Text(), nullable=True),
        sa.Column("tried_runs", sa.JSON(), nullable=False),
        sa.Column("version_id", sa.Text(), nullable=True),
        sa.Column("exams", sa.JSON(), nullable=False),
        sa.Column("evaluation_run_id", sa.Text(), nullable=True),
        sa.Column("switch_id", sa.Text(), nullable=True),
        sa.Column("started_at", UtcDateTime(), nullable=False),
        sa.Column("ended_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_monitoring_refreshes")),
    )
    with op.batch_alter_table("monitoring_refreshes", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_monitoring_refreshes_line_id"), ["line_id"], unique=False
        )
        batch_op.create_index(
            "uq_monitoring_refreshes_open",
            ["line_id"],
            unique=True,
            sqlite_where=sa.text("ended_at IS NULL"),
            postgresql_where=sa.text("ended_at IS NULL"),
        )


def downgrade() -> None:
    with op.batch_alter_table("monitoring_refreshes", schema=None) as batch_op:
        batch_op.drop_index(
            "uq_monitoring_refreshes_open",
            sqlite_where=sa.text("ended_at IS NULL"),
            postgresql_where=sa.text("ended_at IS NULL"),
        )
        batch_op.drop_index(batch_op.f("ix_monitoring_refreshes_line_id"))

    op.drop_table("monitoring_refreshes")
    with op.batch_alter_table("monitoring_refresh_notes", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_monitoring_refresh_notes_refresh_id"))
        batch_op.drop_index(batch_op.f("ix_monitoring_refresh_notes_line_id"))

    op.drop_table("monitoring_refresh_notes")
    op.drop_table("monitoring_refresh_lines")
