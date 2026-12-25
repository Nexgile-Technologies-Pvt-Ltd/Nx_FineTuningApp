"""Forget the counted rows. They are now kept with the ID of each row, and are counted again when needed.

Revision: projects_0004
After: projects_0003
"""

from alembic import op

revision = "projects_0004"
down_revision = "projects_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DELETE FROM projects_token_counts")
