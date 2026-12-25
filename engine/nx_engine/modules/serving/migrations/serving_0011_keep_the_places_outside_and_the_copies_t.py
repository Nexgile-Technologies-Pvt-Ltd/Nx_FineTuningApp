"""Keep the places outside and the copies there

Revision: serving_0011
After: serving_0010
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "serving_0011"
down_revision = "serving_0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "serving_outside",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("place_id", sa.Text(), nullable=False),
        sa.Column("place_kind", sa.Text(), nullable=False),
        sa.Column("place_name", sa.Text(), nullable=False),
        sa.Column("region", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=True),
        sa.Column("facts", sa.JSON(), nullable=False),
        sa.Column("files", sa.JSON(), nullable=False),
        sa.Column("things", sa.JSON(), nullable=False),
        sa.Column("notes", sa.JSON(), nullable=False),
        sa.Column("gpu", sa.Text(), nullable=False),
        sa.Column("price_path", sa.Text(), nullable=False),
        sa.Column("units", sa.BigInteger(), nullable=False),
        sa.Column("cost_confirmed_by", sa.Text(), nullable=True),
        sa.Column("sent_by", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("ready_at", UtcDateTime(), nullable=True),
        sa.Column("counted_until", UtcDateTime(), nullable=True),
        sa.Column("checked_at", UtcDateTime(), nullable=True),
        sa.Column("differences", sa.JSON(), nullable=True),
        sa.Column("removed_at", UtcDateTime(), nullable=True),
        sa.Column("left_there", sa.JSON(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("next_step", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_serving_outside")),
    )
    with op.batch_alter_table("serving_outside", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_serving_outside_line_id"), ["line_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_serving_outside_version_id"), ["version_id"], unique=False
        )

    op.create_table(
        "serving_places",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("settings", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.Column("changed_by", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_serving_places")),
        info={"projects": "shared: accounts that an administrator has added for all projects"},
    )


def downgrade() -> None:
    op.drop_table("serving_places")
    with op.batch_alter_table("serving_outside", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_serving_outside_version_id"))
        batch_op.drop_index(batch_op.f("ix_serving_outside_line_id"))

    op.drop_table("serving_outside")
