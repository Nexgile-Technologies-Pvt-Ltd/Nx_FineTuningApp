"""One running move for each task, on a team server too.

PostgreSQL did not know that the rule counts only for moves that have not ended. So a task
could move only once there.

Revision: router_0015
After: router_0014
"""

import sqlalchemy as sa
from alembic import op

revision = "router_0015"
down_revision = "router_0014"
branch_labels = None
depends_on = None

NAME = "uq_router_rollouts_task"
RUNNING = sa.text("ended_at IS NULL")


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.drop_index(NAME, "router_rollouts")
        op.create_index(NAME, "router_rollouts", ["task"], unique=True, postgresql_where=RUNNING)


def downgrade() -> None:
    """The rule from before would refuse the moves that are there now."""
