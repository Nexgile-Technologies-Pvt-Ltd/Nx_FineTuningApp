"""Remember who started a job, and how long it had worked at its last checkpoint

Revision: core_0004
After: core_0003
"""

import sqlalchemy as sa
from alembic import op

revision = "core_0004"
down_revision = "core_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("core_jobs") as table:
        table.add_column(sa.Column("saved_seconds", sa.Float(), server_default="0", nullable=False))
        table.add_column(sa.Column("caller", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("core_jobs") as table:
        table.drop_column("caller")
        table.drop_column("saved_seconds")
