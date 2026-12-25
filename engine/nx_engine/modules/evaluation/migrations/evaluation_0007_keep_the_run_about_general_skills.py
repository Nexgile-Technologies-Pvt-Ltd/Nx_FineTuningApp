"""Keep which run about general skills a decision rests on.

Revision: evaluation_0007
After: evaluation_0006
"""

import sqlalchemy as sa
from alembic import op

revision = "evaluation_0007"
down_revision = "evaluation_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("evaluation_gates", schema=None) as batch_op:
        batch_op.add_column(sa.Column("general_run_id", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("evaluation_gates", schema=None) as batch_op:
        batch_op.drop_column("general_run_id")
