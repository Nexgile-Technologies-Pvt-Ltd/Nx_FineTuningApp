"""the team servers that the user has added

Revision: desktop_0001
After: nothing
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "desktop_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "desktop_servers",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("address", sa.Text(), nullable=False),
        sa.Column("version", sa.Text(), nullable=False),
        sa.Column("sign_in", sa.Text(), nullable=False),
        sa.Column("is_signed_in", sa.Boolean(), nullable=False),
        sa.Column("person", sa.Text(), nullable=True),
        sa.Column("person_id", sa.Text(), nullable=True),
        sa.Column("ends_at", UtcDateTime(), nullable=True),
        sa.Column("rule_id", sa.Text(), nullable=True),
        sa.Column("added_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_desktop_servers")),
        sa.UniqueConstraint("address", name=op.f("uq_desktop_servers_address")),
    )


def downgrade() -> None:
    op.drop_table("desktop_servers")
