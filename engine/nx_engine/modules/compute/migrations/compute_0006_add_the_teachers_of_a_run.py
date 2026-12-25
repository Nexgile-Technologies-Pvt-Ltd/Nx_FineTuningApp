"""Add the teachers of a run

Revision: compute_0006
After: compute_0005
"""

import sqlalchemy as sa
from alembic import op

revision = "compute_0006"
down_revision = "compute_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("compute_runs", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("teacher_dirs", sa.Text(), server_default="[]", nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("compute_runs", schema=None) as batch_op:
        batch_op.drop_column("teacher_dirs")
