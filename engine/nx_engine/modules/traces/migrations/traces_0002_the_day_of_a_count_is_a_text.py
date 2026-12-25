"""the day of a count is a text

Revision: traces_0002
After: traces_0001
"""

import sqlalchemy as sa
from alembic import op

revision = "traces_0002"
down_revision = "traces_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("traces_left_out", schema=None) as batch_op:
        batch_op.alter_column(
            "day", existing_type=sa.DATE(), type_=sa.Text(), existing_nullable=False
        )


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        return  # SQLite keeps a day as the same text, and would make a number of it here.
    op.alter_column(
        "traces_left_out",
        "day",
        existing_type=sa.Text(),
        type_=sa.DATE(),
        existing_nullable=False,
        postgresql_using="day::date",
    )
