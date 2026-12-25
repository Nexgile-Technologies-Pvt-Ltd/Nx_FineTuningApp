"""Keep the tests of the graders of reinforcement tuning

Revision: training_0007
After: training_0006
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "training_0007"
down_revision = "training_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "training_grader_tests",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("test_set_id", sa.Text(), nullable=False),
        sa.Column("test_set_version", sa.BigInteger(), nullable=False),
        sa.Column("test_set_name", sa.Text(), nullable=False),
        sa.Column("dataset_version_id", sa.Text(), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("problems", sa.JSON(), nullable=False),
        sa.Column("outcomes", sa.JSON(), nullable=False),
        sa.Column("judge_models", sa.JSON(), nullable=False),
        sa.Column("made_by", sa.Text(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_training_grader_tests")),
    )
    with op.batch_alter_table("training_grader_tests", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_training_grader_tests_line_id"), ["line_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_training_grader_tests_project_id"), ["project_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("training_grader_tests", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_training_grader_tests_project_id"))
        batch_op.drop_index(batch_op.f("ix_training_grader_tests_line_id"))

    op.drop_table("training_grader_tests")
