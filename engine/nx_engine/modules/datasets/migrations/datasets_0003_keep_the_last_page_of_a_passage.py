"""Keep the last page of a passage, because a passage can go over to another page.

Revision: datasets_0003
After: datasets_0002
"""

import sqlalchemy as sa
from alembic import op

revision = "datasets_0003"
down_revision = "datasets_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Passages from before stay empty here: nobody knows where they end.
    op.add_column("datasets_passage", sa.Column("last_page", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("datasets_passage", "last_page")
