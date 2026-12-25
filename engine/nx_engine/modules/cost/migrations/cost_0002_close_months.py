"""Add closed months, the customer's codes, the counting rule and live times

Revision: cost_0002
After: cost_0001
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "cost_0002"
down_revision = "cost_0001"
branch_labels = None
depends_on = None

# A closed month never changes. The database itself makes sure of it.
ONLY_ADD = {
    "sqlite": (
        "CREATE TRIGGER cost_months_no_update BEFORE UPDATE ON cost_months "
        "BEGIN SELECT RAISE(ABORT, 'a closed month never changes'); END",
        "CREATE TRIGGER cost_months_no_delete BEFORE DELETE ON cost_months "
        "BEGIN SELECT RAISE(ABORT, 'a closed month never changes'); END",
    ),
    "postgresql": (
        "CREATE FUNCTION cost_months_only_add() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN RAISE EXCEPTION 'a closed month never changes'; END $$",
        "CREATE TRIGGER cost_months_only_add BEFORE UPDATE OR DELETE ON cost_months "
        "FOR EACH ROW EXECUTE FUNCTION cost_months_only_add()",
    ),
}


def upgrade() -> None:
    op.create_table(
        "cost_codes",
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("kind", "value", name=op.f("pk_cost_codes")),
    )
    op.create_table(
        "cost_counting_rule",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("line_counts_when", sa.Text(), nullable=False),
        sa.Column("at_least_days", sa.BigInteger(), nullable=False),
        sa.Column("count_retrains", sa.Boolean(), nullable=False),
        sa.Column("count_experiments", sa.Boolean(), nullable=False),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cost_counting_rule")),
    )
    op.create_table(
        "cost_live_times",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("line_name", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("project_name", sa.Text(), nullable=False),
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("version_name", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("started_at", UtcDateTime(), nullable=False),
        sa.Column("ended_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cost_live_times")),
    )
    op.create_index(op.f("ix_cost_live_times_line_id"), "cost_live_times", ["line_id"])
    op.create_index(
        "uq_cost_live_times_now",
        "cost_live_times",
        ["version_id"],
        unique=True,
        sqlite_where=sa.text("ended_at IS NULL"),
        postgresql_where=sa.text("ended_at IS NULL"),
    )
    op.create_table(
        "cost_months",
        sa.Column("month", sa.Text(), nullable=False),
        sa.Column("closed_at", UtcDateTime(), nullable=False),
        sa.Column("through_sequence", sa.BigInteger(), nullable=False),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.Column("report", sa.Text(), nullable=False),
        sa.Column("costs_file", sa.Text(), nullable=False),
        sa.Column("lines_file", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("month", name=op.f("pk_cost_months")),
    )
    for statement in ONLY_ADD[op.get_bind().dialect.name]:
        op.execute(statement)


def downgrade() -> None:
    op.drop_table("cost_months")
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION cost_months_only_add")
    op.drop_index("uq_cost_live_times_now", table_name="cost_live_times")
    op.drop_index(op.f("ix_cost_live_times_line_id"), table_name="cost_live_times")
    op.drop_table("cost_live_times")
    op.drop_table("cost_counting_rule")
    op.drop_table("cost_codes")
