"""Create the table for the number of servers of a model line.

Revision: serving_0007
After: serving_0006
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "serving_0007"
down_revision = "serving_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "serving_scaling",
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("least", sa.BigInteger(), nullable=False),
        sa.Column("most", sa.BigInteger(), nullable=False),
        sa.Column("limit_ms", sa.BigInteger(), nullable=True),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.Column("changed_by", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("line_id", name=op.f("pk_serving_scaling")),
    )


def downgrade() -> None:
    op.drop_table("serving_scaling")
