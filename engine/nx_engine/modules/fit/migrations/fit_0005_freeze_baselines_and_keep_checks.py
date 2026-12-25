"""Freeze what the work costs, and keep the repeated checks.

Revision: fit_0005
After: fit_0004
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "fit_0005"
down_revision = "fit_0004"
branch_labels = None
depends_on = None

# A baseline never changes. The database itself makes sure of it. A row goes only with its model line.
NO_CHANGE = {
    "sqlite": (
        "CREATE TRIGGER fit_baselines_no_update BEFORE UPDATE ON fit_baselines "
        "BEGIN SELECT RAISE(ABORT, 'a frozen baseline never changes'); END",
    ),
    "postgresql": (
        "CREATE FUNCTION fit_baselines_no_update() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN RAISE EXCEPTION 'a frozen baseline never changes'; END $$",
        "CREATE TRIGGER fit_baselines_no_update BEFORE UPDATE ON fit_baselines "
        "FOR EACH ROW EXECUTE FUNCTION fit_baselines_no_update()",
    ),
}


def upgrade() -> None:
    op.create_table(
        "fit_baselines",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("number", sa.BigInteger(), nullable=False),
        sa.Column("frozen_at", UtcDateTime(), nullable=False),
        sa.Column("frozen_by", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("content", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fit_baselines")),
        sa.UniqueConstraint("line_id", "number", name=op.f("uq_fit_baselines_line_id_number")),
    )
    op.create_table(
        "fit_checks",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("checked_at", UtcDateTime(), nullable=False),
        sa.Column("by_hand", sa.Boolean(), nullable=False),
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.Column("volume_note", sa.Text(), nullable=False),
        sa.Column("problem", sa.Text(), nullable=True),
        sa.Column("answer_before", sa.Text(), nullable=False),
        sa.Column("answer", sa.Text(), nullable=False),
        sa.Column("verdict_before_id", sa.Text(), nullable=False),
        sa.Column("verdict_id", sa.Text(), nullable=True),
        sa.Column("estimate_id", sa.Text(), nullable=True),
        sa.Column("advice", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("seen_at", UtcDateTime(), nullable=True),
        sa.Column("seen_by", sa.Text(), nullable=True),
        sa.Column("note", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fit_checks")),
    )
    op.create_index("ix_fit_checks_line", "fit_checks", ["line_id", "id"])
    op.create_table(
        "fit_watch",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("change_percent", sa.BigInteger(), nullable=False),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("project_id", name=op.f("pk_fit_watch")),
    )
    for statement in NO_CHANGE[op.get_bind().dialect.name]:
        op.execute(statement)


def downgrade() -> None:
    op.drop_table("fit_watch")
    op.drop_index("ix_fit_checks_line", table_name="fit_checks")
    op.drop_table("fit_checks")
    op.drop_table("fit_baselines")
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION fit_baselines_no_update")
