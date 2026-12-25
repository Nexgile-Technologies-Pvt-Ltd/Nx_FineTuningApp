"""Add the queue of the cluster: shares of business units, priority and interruptions of runs.

Revision: compute_0005
After: compute_0004
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "compute_0005"
down_revision = "compute_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "compute_cluster_shares",
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("unit", sa.Text(), nullable=False),
        sa.Column("gpus", sa.BigInteger(), nullable=False),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_compute_cluster_shares")),
        info={"projects": "shared: the shares of all business units, without anything of a run"},
    )
    with op.batch_alter_table("compute_runs", schema=None) as batch_op:
        batch_op.add_column(sa.Column("unit", sa.Text(), nullable=True))
        batch_op.add_column(
            sa.Column("priority", sa.Text(), nullable=False, server_default="normal")
        )
        batch_op.add_column(
            sa.Column("waits", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch_op.add_column(
            sa.Column("interruptions", sa.BigInteger(), nullable=False, server_default="0")
        )
        batch_op.add_column(sa.Column("expected_start", UtcDateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("compute_runs", schema=None) as batch_op:
        batch_op.drop_column("expected_start")
        batch_op.drop_column("interruptions")
        batch_op.drop_column("waits")
        batch_op.drop_column("priority")
        batch_op.drop_column("unit")

    op.drop_table("compute_cluster_shares")
