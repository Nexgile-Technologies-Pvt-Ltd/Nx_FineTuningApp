"""Keep the simulated tools of tool-using agents

Revision: training_0008
After: training_0007
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "training_0008"
down_revision = "training_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "training_tool_sets",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("dataset_version_id", sa.Text(), nullable=True),
        sa.Column("hidden_secrets", sa.BigInteger(), nullable=False),
        sa.Column("notes", sa.JSON(), nullable=False),
        sa.Column("made_by", sa.Text(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_training_tool_sets")),
    )
    with op.batch_alter_table("training_tool_sets", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_training_tool_sets_line_id"), ["line_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_training_tool_sets_project_id"), ["project_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("training_tool_sets", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_training_tool_sets_project_id"))
        batch_op.drop_index(batch_op.f("ix_training_tool_sets_line_id"))

    op.drop_table("training_tool_sets")
