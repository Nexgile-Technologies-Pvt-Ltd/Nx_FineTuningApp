"""Mark the team servers that came with the settings of the organisation

Revision: desktop_0002
After: desktop_0001
"""

import sqlalchemy as sa
from alembic import op

revision = "desktop_0002"
down_revision = "desktop_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("desktop_servers", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("is_managed", sa.Boolean(), server_default=sa.false(), nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("desktop_servers", schema=None) as batch_op:
        batch_op.drop_column("is_managed")
