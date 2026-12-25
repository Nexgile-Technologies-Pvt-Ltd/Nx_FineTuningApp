"""Forget when a model file was written, because its digest is compared each time

Revision: serving_0003
After: serving_0002
"""

import sqlalchemy as sa
from alembic import op

revision = "serving_0003"
down_revision = "serving_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("serving_model_files", schema=None) as batch_op:
        batch_op.drop_column("changed_ns")


def downgrade() -> None:
    with op.batch_alter_table("serving_model_files", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("changed_ns", sa.BigInteger(), nullable=False, server_default="0")
        )
