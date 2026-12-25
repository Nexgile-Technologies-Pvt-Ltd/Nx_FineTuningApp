"""Keep the custom scripts and the admin's rule for them

Revision: training_0006
After: training_0005
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "training_0006"
down_revision = "training_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "training_script_rules",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("allowed", sa.Boolean(), nullable=False),
        sa.Column("max_gpus", sa.BigInteger(), nullable=False),
        sa.Column("block_from", sa.Text(), nullable=False),
        sa.Column("block_unchecked", sa.Boolean(), nullable=False),
        sa.Column("changed_by", sa.Text(), nullable=False),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_training_script_rules")),
    )
    op.create_table(
        "training_scripts",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("entry", sa.Text(), nullable=False),
        sa.Column("gpus", sa.BigInteger(), nullable=False),
        sa.Column("silence_minutes", sa.BigInteger(), nullable=False),
        sa.Column("wheels", sa.JSON(), nullable=False),
        sa.Column("holes", sa.JSON(), nullable=False),
        sa.Column("checked_at", UtcDateTime(), nullable=True),
        sa.Column("check_problem", sa.Text(), nullable=True),
        sa.Column("added_by", sa.Text(), nullable=False),
        sa.Column("added_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_training_scripts")),
    )
    with op.batch_alter_table("training_scripts", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_training_scripts_project_id"), ["project_id"], unique=False
        )



def downgrade() -> None:
    with op.batch_alter_table("training_scripts", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_training_scripts_project_id"))

    op.drop_table("training_scripts")
    op.drop_table("training_script_rules")
