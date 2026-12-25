"""Keep the file of an own grader, so that it can go along with a test set.

Revision: evaluation_0010
After: evaluation_0009
"""

import sqlalchemy as sa
from alembic import op

revision = "evaluation_0010"
down_revision = "evaluation_0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("evaluation_grader_packages", schema=None) as batch_op:
        batch_op.add_column(sa.Column("content", sa.LargeBinary(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("evaluation_grader_packages", schema=None) as batch_op:
        batch_op.drop_column("content")
