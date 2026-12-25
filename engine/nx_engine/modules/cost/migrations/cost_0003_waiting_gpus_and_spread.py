"""Mark the GPU time in which a server waited, and keep over how many months training is spread

Revision: cost_0003
After: cost_0002
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "cost_0003"
down_revision = "cost_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # A plain new column. It does not copy the table, so the triggers of the ledger stay.
    op.add_column("cost_entries", sa.Column("idle", sa.Boolean(), nullable=True))
    op.create_table(
        "cost_spread",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("months", sa.BigInteger(), nullable=False),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cost_spread")),
    )


def downgrade() -> None:
    op.drop_table("cost_spread")
    op.drop_column("cost_entries", "idle")
