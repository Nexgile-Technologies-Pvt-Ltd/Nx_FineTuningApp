"""Create the tables for guardrails

Revision: serving_0006
After: serving_0005
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "serving_0006"
down_revision = "serving_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "serving_guardrails",
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("settings", sa.Text(), nullable=False),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.Column("changed_by", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("line_id", name=op.f("pk_serving_guardrails")),
    )
    op.create_table(
        "serving_guard_hits",
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("at", UtcDateTime(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=True),
        sa.Column("rule_id", sa.Text(), nullable=False),
        sa.Column("rule_name", sa.Text(), nullable=False),
        sa.Column("direction", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("count", sa.BigInteger(), nullable=False),
        sa.Column("is_test", sa.Boolean(), nullable=False),
        sa.Column("failed", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("line_id", "at", "id", name=op.f("pk_serving_guard_hits")),
        sqlite_with_rowid=False,
    )
    op.create_table(
        "serving_guard_times",
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("at", UtcDateTime(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("first_ms", sa.Double(), nullable=True),
        sa.Column("total_ms", sa.Double(), nullable=False),
        sa.PrimaryKeyConstraint("version_id", "at", "id", name=op.f("pk_serving_guard_times")),
        sqlite_with_rowid=False,
    )


def downgrade() -> None:
    op.drop_table("serving_guard_times")
    op.drop_table("serving_guard_hits")
    op.drop_table("serving_guardrails")
