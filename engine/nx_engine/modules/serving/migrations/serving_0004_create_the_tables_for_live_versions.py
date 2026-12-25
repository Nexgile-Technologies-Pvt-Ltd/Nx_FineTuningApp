"""Create the tables for the live versions of model lines

Revision: serving_0004
After: serving_0003
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "serving_0004"
down_revision = "serving_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "serving_lines",
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("version_id", sa.Text(), nullable=True),
        sa.Column("previous_version_id", sa.Text(), nullable=True),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("line_id", name=op.f("pk_serving_lines")),
    )
    op.create_table(
        "serving_switches",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("from_version_id", sa.Text(), nullable=True),
        sa.Column("to_version_id", sa.Text(), nullable=False),
        sa.Column("is_rollback", sa.Boolean(), nullable=False),
        sa.Column("allow_break", sa.Boolean(), nullable=False),
        sa.Column("had_break", sa.Boolean(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("asked_by", sa.Text(), nullable=False),
        sa.Column("asked_because", sa.Text(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("next_step", sa.Text(), nullable=True),
        sa.Column("started_at", UtcDateTime(), nullable=False),
        sa.Column("ended_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_serving_switches")),
    )
    with op.batch_alter_table("serving_switches", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_serving_switches_line_id"), ["line_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("serving_switches", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_serving_switches_line_id"))

    op.drop_table("serving_switches")
    op.drop_table("serving_lines")
