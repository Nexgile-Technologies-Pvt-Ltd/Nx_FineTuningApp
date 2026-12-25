"""Datasets that still have rows of deleted traces

Revision: traces_0005
After: traces_0004
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "traces_0005"
down_revision = "traces_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "traces_left_in_dataset",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("dataset_version_id", sa.Text(), nullable=False),
        sa.Column("dataset_name", sa.Text(), nullable=False),
        sa.Column("traces", sa.BigInteger(), nullable=False),
        sa.Column("last_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint(
            "project_id", "dataset_version_id", name=op.f("pk_traces_left_in_dataset")
        ),
    )


def downgrade() -> None:
    op.drop_table("traces_left_in_dataset")
