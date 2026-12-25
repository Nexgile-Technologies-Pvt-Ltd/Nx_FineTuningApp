"""Create the ledger, the budgets and the money that is held

Revision: cost_0001
After: nothing
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "cost_0001"
down_revision = None
branch_labels = None
depends_on = None

# An entry of the ledger never changes. The database itself makes sure of it.
ONLY_ADD = {
    "sqlite": (
        "CREATE TRIGGER cost_entries_no_update BEFORE UPDATE ON cost_entries "
        "BEGIN SELECT RAISE(ABORT, 'a cost entry never changes'); END",
        "CREATE TRIGGER cost_entries_no_delete BEFORE DELETE ON cost_entries "
        "BEGIN SELECT RAISE(ABORT, 'a cost entry never changes'); END",
    ),
    "postgresql": (
        "CREATE FUNCTION cost_entries_only_add() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN RAISE EXCEPTION 'a cost entry never changes'; END $$",
        "CREATE TRIGGER cost_entries_only_add BEFORE UPDATE OR DELETE ON cost_entries "
        "FOR EACH ROW EXECUTE FUNCTION cost_entries_only_add()",
    ),
}


def upgrade() -> None:
    op.create_table(
        "cost_budget_spent",
        sa.Column("budget_id", sa.Text(), nullable=False),
        sa.Column("period_start", sa.Text(), nullable=False),
        sa.Column("micros", sa.BigInteger(), nullable=False),
        sa.Column("picos", sa.BigInteger(), nullable=False),
        sa.Column("open_entries", sa.BigInteger(), nullable=False),
        sa.Column("alerted_percent", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("budget_id", "period_start", name=op.f("pk_cost_budget_spent")),
    )
    op.create_table(
        "cost_budgets",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("scope_id", sa.Text(), nullable=False),
        sa.Column("spending", sa.Text(), nullable=False),
        sa.Column("period", sa.Text(), nullable=False),
        sa.Column("limit_micros", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.Text(), nullable=False),
        sa.Column("when_reached", sa.Text(), nullable=False),
        sa.Column("cheaper_model", sa.Text(), nullable=True),
        sa.Column("switch_at_percent", sa.BigInteger(), nullable=False),
        sa.Column("lowered_below_spent", sa.Boolean(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cost_budgets")),
    )
    op.create_index(
        "uq_cost_budgets_owner",
        "cost_budgets",
        ["scope", "scope_id", "spending", "period"],
        unique=True,
    )

    op.create_table(
        "cost_entries",
        sa.Column(
            "sequence",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("recorded_at", UtcDateTime(), nullable=False),
        sa.Column("occurred_at", UtcDateTime(), nullable=False),
        sa.Column("activity", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=True),
        sa.Column("line_id", sa.Text(), nullable=True),
        sa.Column("job_id", sa.Text(), nullable=True),
        sa.Column("agent_id", sa.Text(), nullable=True),
        sa.Column("business_unit", sa.Text(), nullable=True),
        sa.Column("cost_centre", sa.Text(), nullable=True),
        sa.Column("source_kind", sa.Text(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("item", sa.Text(), nullable=True),
        sa.Column("path", sa.Text(), nullable=True),
        sa.Column("input_tokens", sa.BigInteger(), nullable=True),
        sa.Column("output_tokens", sa.BigInteger(), nullable=True),
        sa.Column("cached_input_tokens", sa.BigInteger(), nullable=True),
        sa.Column("cache_write_tokens", sa.BigInteger(), nullable=True),
        sa.Column("requests", sa.BigInteger(), nullable=True),
        sa.Column("gpu_count", sa.BigInteger(), nullable=True),
        sa.Column("gpu_time", sa.BigInteger(), nullable=True),
        sa.Column("usage_estimated", sa.Boolean(), nullable=False),
        sa.Column("measured", sa.Boolean(), nullable=False),
        sa.Column("basis", sa.Text(), nullable=False),
        sa.Column("amount_micros", sa.BigInteger(), nullable=True),
        sa.Column("amount_picos", sa.BigInteger(), nullable=True),
        sa.Column("currency", sa.Text(), nullable=True),
        sa.Column("price_id", sa.Text(), nullable=True),
        sa.Column("notes", sa.JSON(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("corrects", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("sequence", name=op.f("pk_cost_entries")),
        sa.UniqueConstraint("id", name=op.f("uq_cost_entries_id")),
    )
    op.create_index(op.f("ix_cost_entries_agent_id"), "cost_entries", ["agent_id"], unique=False)
    op.create_index(op.f("ix_cost_entries_corrects"), "cost_entries", ["corrects"], unique=False)
    op.create_index(
        "ix_cost_entries_item", "cost_entries", ["item", "path", "occurred_at"], unique=False
    )
    op.create_index(op.f("ix_cost_entries_job_id"), "cost_entries", ["job_id"], unique=False)
    op.create_index(op.f("ix_cost_entries_line_id"), "cost_entries", ["line_id"], unique=False)
    op.create_index(
        op.f("ix_cost_entries_occurred_at"), "cost_entries", ["occurred_at"], unique=False
    )
    op.create_index(
        op.f("ix_cost_entries_project_id"), "cost_entries", ["project_id"], unique=False
    )
    op.create_index(
        "uq_cost_entries_key",
        "cost_entries",
        ["key"],
        unique=True,
        sqlite_where=sa.text("corrects IS NULL"),
        postgresql_where=sa.text("corrects IS NULL"),
    )

    op.create_table(
        "cost_reservations",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("activity", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=True),
        sa.Column("line_id", sa.Text(), nullable=True),
        sa.Column("job_id", sa.Text(), nullable=True),
        sa.Column("agent_id", sa.Text(), nullable=True),
        sa.Column("amount_micros", sa.BigInteger(), nullable=False),
        sa.Column("amount_picos", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("freed_at", UtcDateTime(), nullable=True),
        sa.Column("engine_run", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cost_reservations")),
        sa.UniqueConstraint("key", name=op.f("uq_cost_reservations_key")),
    )
    op.create_index(
        "ix_cost_reservations_held",
        "cost_reservations",
        ["created_at"],
        unique=False,
        sqlite_where=sa.text("freed_at IS NULL"),
        postgresql_where=sa.text("freed_at IS NULL"),
    )

    for statement in ONLY_ADD[op.get_bind().dialect.name]:
        op.execute(statement)


def downgrade() -> None:
    op.drop_index("ix_cost_reservations_held", table_name="cost_reservations")

    op.drop_table("cost_reservations")
    op.drop_index("uq_cost_entries_key", table_name="cost_entries")
    op.drop_index(op.f("ix_cost_entries_project_id"), table_name="cost_entries")
    op.drop_index(op.f("ix_cost_entries_occurred_at"), table_name="cost_entries")
    op.drop_index(op.f("ix_cost_entries_line_id"), table_name="cost_entries")
    op.drop_index(op.f("ix_cost_entries_job_id"), table_name="cost_entries")
    op.drop_index("ix_cost_entries_item", table_name="cost_entries")
    op.drop_index(op.f("ix_cost_entries_corrects"), table_name="cost_entries")
    op.drop_index(op.f("ix_cost_entries_agent_id"), table_name="cost_entries")

    op.drop_table("cost_entries")
    op.drop_index("uq_cost_budgets_owner", table_name="cost_budgets")

    op.drop_table("cost_budgets")
    op.drop_table("cost_budget_spent")
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION cost_entries_only_add")
