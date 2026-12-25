"""Remember how late it was on a server, so that a wrong clock is noticed

Revision: core_0006
After: core_0005
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "core_0006"
down_revision = "core_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("core_server") as table:
        table.add_column(sa.Column("latest_time", UtcDateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("core_server") as table:
        table.drop_column("latest_time")
