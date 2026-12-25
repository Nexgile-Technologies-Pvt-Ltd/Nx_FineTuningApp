"""Keep notes about cases, and which graders did not pass a case

Revision: evaluation_0003
After: evaluation_0002
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "evaluation_0003"
down_revision = "evaluation_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "evaluation_case_notes",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("test_set_id", sa.Text(), nullable=False),
        sa.Column("case_id", sa.Text(), nullable=False),
        sa.Column("case_key", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["evaluation_cases.id"],
            name=op.f("fk_evaluation_case_notes_case_id_evaluation_cases"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["evaluation_runs.id"],
            name=op.f("fk_evaluation_case_notes_run_id_evaluation_runs"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["test_set_id"],
            ["evaluation_test_sets.id"],
            name=op.f("fk_evaluation_case_notes_test_set_id_evaluation_test_sets"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evaluation_case_notes")),
    )
    with op.batch_alter_table("evaluation_case_notes", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_evaluation_case_notes_case_key"), ["case_key"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_evaluation_case_notes_test_set_id"), ["test_set_id"], unique=False
        )

    with op.batch_alter_table("evaluation_run_cases", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("not_passed_by", sa.JSON(), server_default="[]", nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("evaluation_run_cases", schema=None) as batch_op:
        batch_op.drop_column("not_passed_by")

    with op.batch_alter_table("evaluation_case_notes", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_evaluation_case_notes_test_set_id"))
        batch_op.drop_index(batch_op.f("ix_evaluation_case_notes_case_key"))

    op.drop_table("evaluation_case_notes")
