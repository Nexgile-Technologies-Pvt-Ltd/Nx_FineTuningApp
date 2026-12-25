"""Keep what several experts said about the same rows.

Revision: datasets_0007
After: datasets_0006
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "datasets_0007"
down_revision = "datasets_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "datasets_shared_plan",
        sa.Column(
            "key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("scope", sa.String(length=36), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("settings", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_datasets_shared_plan")),
        sa.UniqueConstraint("scope", "version", name=op.f("uq_datasets_shared_plan_scope_version")),
        info={"projects": "scope or scope in projects_lines.id"},
    )
    op.create_table(
        "datasets_shared_round",
        sa.Column(
            "key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column(
            "version_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False
        ),
        sa.Column("plan_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column(
            "rubric_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False
        ),
        sa.Column("started_by", sa.Text(), nullable=False),
        sa.Column("started_at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["plan_key"],
            ["datasets_shared_plan.key"],
            name=op.f("fk_datasets_shared_round_plan_key_datasets_shared_plan"),
        ),
        sa.ForeignKeyConstraint(
            ["rubric_key"],
            ["datasets_rubric.key"],
            name=op.f("fk_datasets_shared_round_rubric_key_datasets_rubric"),
        ),
        sa.ForeignKeyConstraint(
            ["version_key"],
            ["datasets_version.key"],
            name=op.f("fk_datasets_shared_round_version_key_datasets_version"),
        ),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_datasets_shared_round")),
        sa.UniqueConstraint("id", name=op.f("uq_datasets_shared_round_id")),
    )
    with op.batch_alter_table("datasets_shared_round", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_datasets_shared_round_version_key"), ["version_key"], unique=False
        )

    op.create_table(
        "datasets_shared_category",
        sa.Column(
            "key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column(
            "round_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False
        ),
        sa.Column("category", sa.Text(), nullable=True),
        sa.Column("rows", sa.Integer(), nullable=False),
        sa.Column("allowed_reason", sa.Text(), nullable=True),
        sa.Column("allowed_by", sa.Text(), nullable=True),
        sa.Column("allowed_at", UtcDateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["round_key"],
            ["datasets_shared_round.key"],
            name=op.f("fk_datasets_shared_category_round_key_datasets_shared_round"),
        ),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_datasets_shared_category")),
    )
    with op.batch_alter_table("datasets_shared_category", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_datasets_shared_category_round_key"), ["round_key"], unique=False
        )

    op.create_table(
        "datasets_shared_item",
        sa.Column(
            "key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column(
            "category_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False
        ),
        sa.Column("row_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("rev", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("state", sa.String(length=10), nullable=False),
        sa.Column("decided_by", sa.Text(), nullable=True),
        sa.Column("decided_at", UtcDateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["category_key"],
            ["datasets_shared_category.key"],
            name=op.f("fk_datasets_shared_item_category_key_datasets_shared_category"),
        ),
        sa.ForeignKeyConstraint(
            ["rev"], ["datasets_row.rev"], name=op.f("fk_datasets_shared_item_rev_datasets_row")
        ),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_datasets_shared_item")),
    )
    with op.batch_alter_table("datasets_shared_item", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_datasets_shared_item_category_key"), ["category_key"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_datasets_shared_item_rev"), ["rev"], unique=False)

    op.create_table(
        "datasets_shared_task",
        sa.Column(
            "key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("item_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("person_id", sa.String(length=100), nullable=True),
        sa.Column("person_name", sa.Text(), nullable=True),
        sa.Column("state", sa.String(length=10), nullable=False),
        sa.Column("assigned_at", UtcDateTime(), nullable=False),
        sa.Column("due_at", UtcDateTime(), nullable=False),
        sa.Column("answer", sa.String(length=8), nullable=True),
        sa.Column("points", sa.Text(), nullable=True),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("seconds", sa.Float(), nullable=True),
        sa.Column("answered_at", UtcDateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["item_key"],
            ["datasets_shared_item.key"],
            name=op.f("fk_datasets_shared_task_item_key_datasets_shared_item"),
        ),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_datasets_shared_task")),
    )
    with op.batch_alter_table("datasets_shared_task", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_datasets_shared_task_item_key"), ["item_key"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_datasets_shared_task_person_id"), ["person_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("datasets_shared_task", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_datasets_shared_task_person_id"))
        batch_op.drop_index(batch_op.f("ix_datasets_shared_task_item_key"))

    op.drop_table("datasets_shared_task")
    with op.batch_alter_table("datasets_shared_item", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_datasets_shared_item_rev"))
        batch_op.drop_index(batch_op.f("ix_datasets_shared_item_category_key"))

    op.drop_table("datasets_shared_item")
    with op.batch_alter_table("datasets_shared_category", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_datasets_shared_category_round_key"))

    op.drop_table("datasets_shared_category")
    with op.batch_alter_table("datasets_shared_round", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_datasets_shared_round_version_key"))

    op.drop_table("datasets_shared_round")
    op.drop_table("datasets_shared_plan")
