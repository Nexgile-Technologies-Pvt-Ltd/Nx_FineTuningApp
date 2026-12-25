"""Add GPU servers

Revision: compute_0004
After: compute_0003
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "compute_0004"
down_revision = "compute_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "compute_servers",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("host", sa.Text(), nullable=False),
        sa.Column("port", sa.BigInteger(), nullable=False),
        sa.Column("user", sa.Text(), nullable=False),
        sa.Column("key_path", sa.Text(), nullable=True),
        sa.Column("has_password", sa.Boolean(), nullable=False),
        sa.Column("known_key", sa.Text(), nullable=True),
        sa.Column("jump_host", sa.Text(), nullable=True),
        sa.Column("jump_port", sa.BigInteger(), nullable=True),
        sa.Column("jump_user", sa.Text(), nullable=True),
        sa.Column("known_jump_key", sa.Text(), nullable=True),
        sa.Column("folder", sa.Text(), nullable=False),
        sa.Column("removes_runs", sa.Boolean(), nullable=False),
        sa.Column("gpu_id", sa.Text(), nullable=True),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("shown_key", sa.Text(), nullable=True),
        sa.Column("shown_by_jump", sa.Boolean(), nullable=False),
        sa.Column("machine", sa.Text(), nullable=True),
        sa.Column("problem", sa.Text(), nullable=True),
        sa.Column("next_step", sa.Text(), nullable=True),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("checked_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_compute_servers")),
        info={"projects": "shared: only routes that need a role for every project show it"},
    )
    with op.batch_alter_table("compute_runs", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("is_there", sa.Boolean(), server_default=sa.false(), nullable=False)
        )
        batch_op.add_column(
            sa.Column("is_busy", sa.Boolean(), server_default=sa.false(), nullable=False)
        )
        batch_op.add_column(
            sa.Column("even_if_busy", sa.Boolean(), server_default=sa.false(), nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("compute_runs", schema=None) as batch_op:
        batch_op.drop_column("even_if_busy")
        batch_op.drop_column("is_busy")
        batch_op.drop_column("is_there")

    op.drop_table("compute_servers")
