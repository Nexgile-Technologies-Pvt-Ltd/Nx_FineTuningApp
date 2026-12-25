"""why a person sent a text back

Revision: sources_0007
After: sources_0006
"""

import sqlalchemy as sa
from alembic import op

revision = "sources_0007"
down_revision = "sources_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("sources_version", schema=None) as batch_op:
        batch_op.add_column(sa.Column("doubt", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("sources_version", schema=None) as batch_op:
        batch_op.drop_column("doubt")
