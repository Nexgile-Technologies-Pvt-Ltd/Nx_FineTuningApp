"""Keep which stored request of an agent a row was made from.

Revision: datasets_0008
After: datasets_0007
"""

import sqlalchemy as sa
from alembic import op

revision = "datasets_0008"
down_revision = "datasets_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Rows from before stay empty here: nobody knows their request.
    op.add_column("datasets_row", sa.Column("trace_id", sa.Text(), nullable=True))
    op.create_index(
        "ix_datasets_row_trace_id",
        "datasets_row",
        ["trace_id"],
        unique=False,
        sqlite_where=sa.text("trace_id IS NOT NULL"),
        postgresql_where=sa.text("trace_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_datasets_row_trace_id", table_name="datasets_row")
    op.drop_column("datasets_row", "trace_id")
