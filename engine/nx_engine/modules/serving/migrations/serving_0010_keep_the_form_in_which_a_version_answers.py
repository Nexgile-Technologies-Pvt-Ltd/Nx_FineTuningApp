"""Keep the form in which a version answers

Revision: serving_0010
After: serving_0009
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "serving_0010"
down_revision = "serving_0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "serving_forms",
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("original_version_id", sa.Text(), nullable=False),
        sa.Column("engine", sa.Text(), nullable=False),
        sa.Column("precision", sa.Text(), nullable=False),
        sa.Column("memory_bytes", sa.BigInteger(), nullable=True),
        sa.Column("tested_on", sa.Text(), nullable=True),
        sa.Column("tested_with", sa.Text(), nullable=True),
        sa.Column("tokens_per_second", sa.Double(), nullable=True),
        sa.Column("speed_device", sa.Text(), nullable=True),
        sa.Column("speed_at", UtcDateTime(), nullable=True),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("version_id", name=op.f("pk_serving_forms")),
    )
    with op.batch_alter_table("serving_forms", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_serving_forms_line_id"), ["line_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_serving_forms_original_version_id"),
            ["original_version_id"],
            unique=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("serving_forms", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_serving_forms_original_version_id"))
        batch_op.drop_index(batch_op.f("ix_serving_forms_line_id"))

    op.drop_table("serving_forms")
