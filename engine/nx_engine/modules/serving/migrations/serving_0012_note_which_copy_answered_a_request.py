"""Note which copy at another place answered a request

Revision: serving_0012
After: serving_0011
"""

import sqlalchemy as sa
from alembic import op

revision = "serving_0012"
down_revision = "serving_0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("serving_requests", schema=None) as batch_op:
        batch_op.add_column(sa.Column("copy_id", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("serving_requests", schema=None) as batch_op:
        batch_op.drop_column("copy_id")
