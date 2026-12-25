"""Remember where a server was restored from, and what a test of its backups found

Revision: core_0005
After: core_0004
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "core_0005"
down_revision = "core_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("core_server") as table:
        table.add_column(sa.Column("restored_from", sa.Text(), nullable=True))
        table.add_column(sa.Column("restored_at", UtcDateTime(), nullable=True))
        table.add_column(sa.Column("restore_report", sa.JSON(none_as_null=True), nullable=True))
        table.add_column(sa.Column("on_hold_since", UtcDateTime(), nullable=True))
        table.add_column(sa.Column("damaged_pieces", sa.JSON(none_as_null=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("core_server") as table:
        for name in (
            "damaged_pieces",
            "on_hold_since",
            "restore_report",
            "restored_at",
            "restored_from",
        ):
            table.drop_column(name)
