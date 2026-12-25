"""Keep what another part of the app had found when it asked for a check.

Revision: fit_0009
After: fit_0008
"""

import sqlalchemy as sa
from alembic import op

revision = "fit_0009"
down_revision = "fit_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("fit_checks", schema=None) as batch_op:
        batch_op.add_column(sa.Column("because", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("fit_checks", schema=None) as batch_op:
        batch_op.drop_column("because")
