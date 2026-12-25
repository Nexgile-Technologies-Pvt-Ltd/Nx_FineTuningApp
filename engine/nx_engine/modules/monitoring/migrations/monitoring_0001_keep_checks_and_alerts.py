"""keep_checks_and_alerts

Revision: monitoring_0001
After: nothing
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "monitoring_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "monitoring_alerts",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=True),
        sa.Column("version_id", sa.Text(), nullable=True),
        sa.Column("check_id", sa.Text(), nullable=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("detail", sa.Text(), nullable=False),
        sa.Column("next_step", sa.Text(), nullable=False),
        sa.Column("findings", sa.JSON(), nullable=False),
        sa.Column("count", sa.BigInteger(), nullable=False),
        sa.Column("first_at", UtcDateTime(), nullable=False),
        sa.Column("last_at", UtcDateTime(), nullable=False),
        sa.Column("shown_at", UtcDateTime(), nullable=True),
        sa.Column("closed_at", UtcDateTime(), nullable=True),
        sa.Column("closed_by", sa.Text(), nullable=True),
        sa.Column("close_reason", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_monitoring_alerts")),
    )
    with op.batch_alter_table("monitoring_alerts", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_monitoring_alerts_line_id"), ["line_id"], unique=False)
        batch_op.create_index(
            "uq_monitoring_alerts_open",
            ["subject", "kind"],
            unique=True,
            sqlite_where=sa.text("closed_at IS NULL"),
            postgresql_where=sa.text("closed_at IS NULL"),
        )

    op.create_table(
        "monitoring_checks",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("version_name", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("by_hand", sa.Boolean(), nullable=False),
        sa.Column("due_at", UtcDateTime(), nullable=False),
        sa.Column("is_late", sa.Boolean(), nullable=False),
        sa.Column("started_at", UtcDateTime(), nullable=True),
        sa.Column("ended_at", UtcDateTime(), nullable=True),
        sa.Column("run_id", sa.Text(), nullable=True),
        sa.Column("test_set_id", sa.Text(), nullable=True),
        sa.Column("test_set_version", sa.BigInteger(), nullable=True),
        sa.Column("parts", sa.JSON(), nullable=False),
        sa.Column("findings", sa.JSON(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("next_step", sa.Text(), nullable=True),
        sa.Column("start_kind", sa.Text(), nullable=True),
        sa.Column("is_start", sa.Boolean(), nullable=False),
        sa.Column("worked_seconds", sa.BigInteger(), nullable=False),
        sa.Column("notes", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_monitoring_checks")),
    )
    with op.batch_alter_table("monitoring_checks", schema=None) as batch_op:
        batch_op.create_index("ix_monitoring_checks_line_id_id", ["line_id", "id"], unique=False)
        batch_op.create_index(batch_op.f("ix_monitoring_checks_state"), ["state"], unique=False)
        batch_op.create_index(
            "uq_monitoring_checks_open",
            ["version_id"],
            unique=True,
            sqlite_where=sa.text("state IN ('waiting', 'running')"),
            postgresql_where=sa.text("state IN ('waiting', 'running')"),
        )

    op.create_table(
        "monitoring_rounds",
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("next_at", UtcDateTime(), nullable=False),
        sa.Column("last_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("name", name=op.f("pk_monitoring_rounds")),
    )
    op.create_table(
        "monitoring_schedules",
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("next_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("line_id", name=op.f("pk_monitoring_schedules")),
    )
    op.create_table(
        "monitoring_starts",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("test_set_id", sa.Text(), nullable=False),
        sa.Column("test_set_version", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("parts", sa.JSON(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_monitoring_starts")),
        sa.UniqueConstraint(
            "version_id",
            "test_set_id",
            "test_set_version",
            name=op.f("uq_monitoring_starts_version_id_test_set_id_test_set_version"),
        ),
    )
    with op.batch_alter_table("monitoring_starts", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_monitoring_starts_line_id"), ["line_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("monitoring_starts", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_monitoring_starts_line_id"))

    op.drop_table("monitoring_starts")
    op.drop_table("monitoring_schedules")
    op.drop_table("monitoring_rounds")
    with op.batch_alter_table("monitoring_checks", schema=None) as batch_op:
        batch_op.drop_index(
            "uq_monitoring_checks_open",
            sqlite_where=sa.text("state IN ('waiting', 'running')"),
            postgresql_where=sa.text("state IN ('waiting', 'running')"),
        )
        batch_op.drop_index(batch_op.f("ix_monitoring_checks_state"))
        batch_op.drop_index("ix_monitoring_checks_line_id_id")

    op.drop_table("monitoring_checks")
    with op.batch_alter_table("monitoring_alerts", schema=None) as batch_op:
        batch_op.drop_index(
            "uq_monitoring_alerts_open",
            sqlite_where=sa.text("closed_at IS NULL"),
            postgresql_where=sa.text("closed_at IS NULL"),
        )
        batch_op.drop_index(batch_op.f("ix_monitoring_alerts_line_id"))

    op.drop_table("monitoring_alerts")
