"""Add the plan and the payments of a run

Revision: training_0002
After: training_0001
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "training_0002"
down_revision = "training_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("training_runs", schema=None) as batch_op:
        batch_op.add_column(sa.Column("planned_seconds", sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column("planned_micros", sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column("currency", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("held_micros", sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column("part_started_at", UtcDateTime(), nullable=True))
        # With a value for the runs that are already there.
        batch_op.add_column(
            sa.Column("more_reservations", sa.JSON(), nullable=False, server_default="[]")
        )
        batch_op.add_column(
            sa.Column("settled_seconds", sa.BigInteger(), nullable=False, server_default="0")
        )


def downgrade() -> None:
    with op.batch_alter_table("training_runs", schema=None) as batch_op:
        batch_op.drop_column("settled_seconds")
        batch_op.drop_column("more_reservations")
        batch_op.drop_column("part_started_at")
        batch_op.drop_column("held_micros")
        batch_op.drop_column("currency")
        batch_op.drop_column("planned_micros")
        batch_op.drop_column("planned_seconds")
