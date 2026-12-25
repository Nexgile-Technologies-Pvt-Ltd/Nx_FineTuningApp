"""Create the tables for the speed and use of live versions

Revision: serving_0005
After: serving_0004
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "serving_0005"
down_revision = "serving_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "serving_gpu_use",
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("minute", UtcDateTime(), nullable=False),
        sa.Column("looks", sa.BigInteger(), nullable=False),
        sa.Column("percent_sum", sa.Double(), nullable=False),
        sa.PrimaryKeyConstraint("version_id", "minute", name=op.f("pk_serving_gpu_use")),
    )
    op.create_table(
        "serving_requests",
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("at", UtcDateTime(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("agent", sa.Text(), nullable=True),
        sa.Column("first_token_ms", sa.Double(), nullable=True),
        sa.Column("total_ms", sa.Double(), nullable=False),
        sa.Column("input_tokens", sa.BigInteger(), nullable=True),
        sa.Column("output_tokens", sa.BigInteger(), nullable=True),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("version_id", "at", "id", name=op.f("pk_serving_requests")),
        sqlite_with_rowid=False,
    )
    op.create_table(
        "serving_served",
        sa.Column("endpoint_id", sa.Text(), nullable=False),
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=True),
        sa.Column("started_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("endpoint_id", name=op.f("pk_serving_served")),
    )
    with op.batch_alter_table("serving_served", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_serving_served_line_id"), ["line_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("serving_served", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_serving_served_line_id"))

    op.drop_table("serving_served")
    op.drop_table("serving_requests")
    op.drop_table("serving_gpu_use")
