"""Where an address is, as an admin has said it (E20.9)

Revision: security_0009
After: security_0008
"""

import sqlalchemy as sa
from alembic import op

revision = "security_0009"
down_revision = "security_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("security_egress_rules", schema=None) as batch_op:
        batch_op.add_column(sa.Column("region", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("security_egress_rules", schema=None) as batch_op:
        batch_op.drop_column("region")
