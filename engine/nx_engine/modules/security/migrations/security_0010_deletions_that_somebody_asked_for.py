"""Deletions that a person has asked for, beside those of the rules (E20.13)

Revision: security_0010
After: security_0009
"""

import sqlalchemy as sa
from alembic import op

revision = "security_0010"
down_revision = "security_0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("security_deletions", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("is_asked", sa.Boolean(), server_default=sa.false(), nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("security_deletions", schema=None) as batch_op:
        batch_op.drop_column("is_asked")
