"""Keep leak tests, and the texts that a model may repeat.

Revision: evaluation_0008
After: evaluation_0007
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "evaluation_0008"
down_revision = "evaluation_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "evaluation_leak_exceptions",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evaluation_leak_exceptions")),
    )
    with op.batch_alter_table("evaluation_leak_exceptions", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_evaluation_leak_exceptions_line_id"), ["line_id"], unique=False
        )

    op.create_table(
        "evaluation_leak_tests",
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("tried", sa.JSON(), nullable=False),
        sa.Column("found", sa.JSON(), nullable=True),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["evaluation_runs.id"],
            name=op.f("fk_evaluation_leak_tests_run_id_evaluation_runs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("run_id", name=op.f("pk_evaluation_leak_tests")),
    )
    with op.batch_alter_table("evaluation_leak_tests", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_evaluation_leak_tests_line_id"), ["line_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_evaluation_leak_tests_version_id"), ["version_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("evaluation_leak_tests", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_evaluation_leak_tests_version_id"))
        batch_op.drop_index(batch_op.f("ix_evaluation_leak_tests_line_id"))

    op.drop_table("evaluation_leak_tests")
    with op.batch_alter_table("evaluation_leak_exceptions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_evaluation_leak_exceptions_line_id"))

    op.drop_table("evaluation_leak_exceptions")
