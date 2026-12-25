"""Keep the estimate and the fit check of a run

Revision: training_0005
After: training_0004
"""

import sqlalchemy as sa
from alembic import op

revision = "training_0005"
down_revision = "training_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("training_runs", schema=None) as batch_op:
        batch_op.add_column(sa.Column("estimate", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("estimate_id", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("verdict_id", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("training_runs", schema=None) as batch_op:
        batch_op.drop_column("verdict_id")
        batch_op.drop_column("estimate_id")
        batch_op.drop_column("estimate")
