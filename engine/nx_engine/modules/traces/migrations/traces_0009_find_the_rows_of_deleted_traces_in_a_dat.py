"""Find the rows of deleted traces in a dataset

Revision: traces_0009
After: traces_0008
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "traces_0009"
down_revision = "traces_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "traces_dataset_checked",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("dataset_version_id", sa.Text(), nullable=False),
        sa.Column("at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint(
            "project_id", "dataset_version_id", name=op.f("pk_traces_dataset_checked")
        ),
    )
    op.create_table(
        "traces_deleted_in_dataset",
        sa.Column("trace_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("trace_id", name=op.f("pk_traces_deleted_in_dataset")),
    )
    with op.batch_alter_table("traces_deleted_in_dataset", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_traces_deleted_in_dataset_project_id"), ["project_id"], unique=False
        )

    op.drop_table("traces_left_in_dataset")


def downgrade() -> None:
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
    with op.batch_alter_table("traces_deleted_in_dataset", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_traces_deleted_in_dataset_project_id"))

    op.drop_table("traces_deleted_in_dataset")
    op.drop_table("traces_dataset_checked")
