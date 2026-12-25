"""Create the estimates table

Revision: compute_0003
After: compute_0002
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "compute_0003"
down_revision = "compute_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "compute_estimates",
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("target_id", sa.Text(), nullable=False),
        sa.Column("device", sa.Text(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("parameters", sa.BigInteger(), nullable=False),
        sa.Column("method", sa.Text(), nullable=False),
        sa.Column("weight_bits", sa.BigInteger(), nullable=False),
        sa.Column("gradient_checkpointing", sa.Boolean(), nullable=False),
        sa.Column("parts", sa.Text(), nullable=False),
        sa.Column("estimated_bytes", sa.BigInteger(), nullable=False),
        sa.Column("used_before_bytes", sa.BigInteger(), nullable=True),
        sa.Column("low_seconds", sa.BigInteger(), nullable=True),
        sa.Column("high_seconds", sa.BigInteger(), nullable=True),
        sa.Column("measured_parts", sa.Text(), nullable=True),
        sa.Column("measured_bytes", sa.BigInteger(), nullable=True),
        sa.Column("tokens", sa.BigInteger(), nullable=True),
        sa.Column("seconds", sa.Float(), nullable=True),
        sa.Column("tokens_per_second", sa.Float(), nullable=True),
        sa.Column("measured_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("run_id", name=op.f("pk_compute_estimates")),
    )
    op.create_index(op.f("ix_compute_estimates_device"), "compute_estimates", ["device"])


def downgrade() -> None:
    op.drop_index(op.f("ix_compute_estimates_device"), table_name="compute_estimates")
    op.drop_table("compute_estimates")
