"""keep_the_live_traffic

Revision: monitoring_0002
After: monitoring_0001
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "monitoring_0002"
down_revision = "monitoring_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "monitoring_expected_changes",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("kinds", sa.JSON(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("set_at", UtcDateTime(), nullable=False),
        sa.Column("set_by", sa.Text(), nullable=False),
        sa.Column("until", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_monitoring_expected_changes")),
    )
    with op.batch_alter_table("monitoring_expected_changes", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_monitoring_expected_changes_line_id"), ["line_id"], unique=False
        )

    op.create_table(
        "monitoring_live_samples",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("trace_id", sa.Text(), nullable=False),
        sa.Column("task", sa.Text(), nullable=True),
        sa.Column("day", UtcDateTime(), nullable=False),
        sa.Column("result", sa.Text(), nullable=False),
        sa.Column("reference_key", sa.Text(), nullable=True),
        sa.Column("reference_name", sa.Text(), nullable=True),
        sa.Column("judge_key", sa.Text(), nullable=True),
        sa.Column("judge_name", sa.Text(), nullable=True),
        sa.Column("scored_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_monitoring_live_samples")),
        sa.UniqueConstraint(
            "line_id", "trace_id", name=op.f("uq_monitoring_live_samples_line_id_trace_id")
        ),
    )
    with op.batch_alter_table("monitoring_live_samples", schema=None) as batch_op:
        batch_op.create_index(
            "ix_monitoring_live_samples_line_id_day", ["line_id", "day"], unique=False
        )

    op.create_table(
        "monitoring_traffic",
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("read_until", UtcDateTime(), nullable=True),
        sa.Column("drawn_until", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("line_id", name=op.f("pk_monitoring_traffic")),
    )
    op.create_table(
        "monitoring_traffic_days",
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("day", UtcDateTime(), nullable=False),
        sa.Column("requests", sa.BigInteger(), nullable=False),
        sa.Column("questions", sa.BigInteger(), nullable=False),
        sa.Column("counts", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("line_id", "day", name=op.f("pk_monitoring_traffic_days")),
    )
    op.create_table(
        "monitoring_traffic_points",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("until", UtcDateTime(), nullable=False),
        sa.Column("point", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_monitoring_traffic_points")),
        sa.UniqueConstraint(
            "line_id",
            "kind",
            "version_id",
            "until",
            name=op.f("uq_monitoring_traffic_points_line_id_kind_version_id_until"),
        ),
    )
    op.create_table(
        "monitoring_traffic_starts",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("since", UtcDateTime(), nullable=False),
        sa.Column("until", UtcDateTime(), nullable=True),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("good", sa.BigInteger(), nullable=False),
        sa.Column("counts", sa.JSON(), nullable=False),
        sa.Column("questions", sa.BigInteger(), nullable=False),
        sa.Column("version_id", sa.Text(), nullable=True),
        sa.Column("version_name", sa.Text(), nullable=True),
        sa.Column("reference_key", sa.Text(), nullable=True),
        sa.Column("reference_name", sa.Text(), nullable=True),
        sa.Column("judge_key", sa.Text(), nullable=True),
        sa.Column("judge_name", sa.Text(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("ended_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_monitoring_traffic_starts")),
    )
    with op.batch_alter_table("monitoring_traffic_starts", schema=None) as batch_op:
        batch_op.create_index(
            "uq_monitoring_traffic_starts_open",
            ["line_id", "kind"],
            unique=True,
            sqlite_where=sa.text("ended_at IS NULL"),
            postgresql_where=sa.text("ended_at IS NULL"),
        )


def downgrade() -> None:
    with op.batch_alter_table("monitoring_traffic_starts", schema=None) as batch_op:
        batch_op.drop_index(
            "uq_monitoring_traffic_starts_open",
            sqlite_where=sa.text("ended_at IS NULL"),
            postgresql_where=sa.text("ended_at IS NULL"),
        )

    op.drop_table("monitoring_traffic_starts")
    op.drop_table("monitoring_traffic_points")
    op.drop_table("monitoring_traffic_days")
    op.drop_table("monitoring_traffic")
    with op.batch_alter_table("monitoring_live_samples", schema=None) as batch_op:
        batch_op.drop_index("ix_monitoring_live_samples_line_id_day")

    op.drop_table("monitoring_live_samples")
    with op.batch_alter_table("monitoring_expected_changes", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_monitoring_expected_changes_line_id"))

    op.drop_table("monitoring_expected_changes")
