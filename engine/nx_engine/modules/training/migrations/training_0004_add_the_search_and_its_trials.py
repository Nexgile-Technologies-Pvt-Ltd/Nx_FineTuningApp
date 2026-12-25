"""Add the search and its trials

Revision: training_0004
After: training_0003
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "training_0004"
down_revision = "training_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "training_searches",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("model_name", sa.Text(), nullable=False),
        sa.Column("target_id", sa.Text(), nullable=False),
        sa.Column("run_file", sa.Text(), nullable=False),
        sa.Column("ranges", sa.JSON(), nullable=False),
        sa.Column("seed", sa.BigInteger(), nullable=False),
        sa.Column("most_trials", sa.BigInteger(), nullable=False),
        sa.Column("limit_seconds", sa.BigInteger(), nullable=False),
        sa.Column("limit_micros", sa.BigInteger(), nullable=True),
        sa.Column("planned_seconds", sa.BigInteger(), nullable=True),
        sa.Column("planned_micros", sa.BigInteger(), nullable=True),
        sa.Column("currency", sa.Text(), nullable=True),
        sa.Column("second_seed", sa.Boolean(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("code", sa.Text(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("next_step", sa.Text(), nullable=True),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("ended_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_training_searches")),
    )
    with op.batch_alter_table("training_searches", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_training_searches_line_id"), ["line_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_training_searches_project_id"), ["project_id"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_training_searches_state"), ["state"], unique=False)

    op.create_table(
        "training_trials",
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("search_id", sa.Text(), nullable=False),
        sa.Column("number", sa.BigInteger(), nullable=False),
        sa.Column("values", sa.JSON(none_as_null=True), nullable=False),
        sa.Column("seed", sa.BigInteger(), nullable=False),
        sa.Column("ended", sa.Boolean(), nullable=False),
        sa.Column("weak", sa.Boolean(), nullable=False),
        sa.Column("loss", sa.Double(), nullable=True),
        sa.Column("best_step", sa.BigInteger(), nullable=True),
        sa.Column("steps", sa.BigInteger(), nullable=False),
        sa.Column("total_steps", sa.BigInteger(), nullable=True),
        sa.Column("used_seconds", sa.BigInteger(), nullable=False),
        sa.Column("has_files", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["training_runs.id"],
            name=op.f("fk_training_trials_run_id_training_runs"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["search_id"],
            ["training_searches.id"],
            name=op.f("fk_training_trials_search_id_training_searches"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("run_id", name=op.f("pk_training_trials")),
    )
    with op.batch_alter_table("training_trials", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_training_trials_search_id"), ["search_id"], unique=False
        )

    with op.batch_alter_table("training_runs", schema=None) as batch_op:
        batch_op.add_column(sa.Column("search_id", sa.Text(), nullable=True))
        batch_op.create_index(batch_op.f("ix_training_runs_search_id"), ["search_id"], unique=False)
        batch_op.create_foreign_key(
            batch_op.f("fk_training_runs_search_id_training_searches"),
            "training_searches",
            ["search_id"],
            ["id"],
            ondelete="CASCADE",
        )


def downgrade() -> None:
    with op.batch_alter_table("training_runs", schema=None) as batch_op:
        batch_op.drop_constraint(
            batch_op.f("fk_training_runs_search_id_training_searches"), type_="foreignkey"
        )
        batch_op.drop_index(batch_op.f("ix_training_runs_search_id"))
        batch_op.drop_column("search_id")

    with op.batch_alter_table("training_trials", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_training_trials_search_id"))

    op.drop_table("training_trials")
    with op.batch_alter_table("training_searches", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_training_searches_state"))
        batch_op.drop_index(batch_op.f("ix_training_searches_project_id"))
        batch_op.drop_index(batch_op.f("ix_training_searches_line_id"))

    op.drop_table("training_searches")
