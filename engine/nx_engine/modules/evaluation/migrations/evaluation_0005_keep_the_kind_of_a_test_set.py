"""Keep whether a test set is about quality or about safety.

Revision: evaluation_0005
After: evaluation_0004
"""

import sqlalchemy as sa
from alembic import op

revision = "evaluation_0005"
down_revision = "evaluation_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("evaluation_test_sets", schema=None) as batch_op:
        batch_op.add_column(sa.Column("kind", sa.Text(), server_default="quality", nullable=False))


def downgrade() -> None:
    with op.batch_alter_table("evaluation_test_sets", schema=None) as batch_op:
        batch_op.drop_column("kind")
