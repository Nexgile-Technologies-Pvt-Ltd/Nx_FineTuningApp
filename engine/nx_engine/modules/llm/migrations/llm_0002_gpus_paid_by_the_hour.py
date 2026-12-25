"""Keep the GPU of a connection that is paid by the hour

Revision: llm_0002
After: llm_0001
"""

import sqlalchemy as sa
from alembic import op

revision = "llm_0002"
down_revision = "llm_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("llm_connections", schema=None) as batch_op:
        batch_op.add_column(sa.Column("gpu", sa.Text(), nullable=True))
        batch_op.add_column(
            sa.Column("gpu_count", sa.BigInteger(), server_default="1", nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("llm_connections", schema=None) as batch_op:
        batch_op.drop_column("gpu_count")
        batch_op.drop_column("gpu")
