"""Create the tables of the estimates and the overrides.

Revision: fit_0002
After: fit_0001
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "fit_0002"
down_revision = "fit_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "fit_estimates",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("inputs", sa.JSON(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fit_estimates")),
    )
    with op.batch_alter_table("fit_estimates", schema=None) as batch_op:
        batch_op.create_index("ix_fit_estimates_line", ["line_id", "id"], unique=False)

    op.create_table(
        "fit_overrides",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("verdict_id", sa.Text(), nullable=True),
        sa.Column("estimate_id", sa.Text(), nullable=True),
        sa.Column("overrules", sa.Text(), nullable=False),
        sa.Column("approver", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("ends_on", sa.Date(), nullable=False),
        sa.Column("closed_at", UtcDateTime(), nullable=True),
        sa.Column("closed_because", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fit_overrides")),
    )
    with op.batch_alter_table("fit_overrides", schema=None) as batch_op:
        batch_op.create_index("ix_fit_overrides_line", ["line_id", "id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("fit_overrides", schema=None) as batch_op:
        batch_op.drop_index("ix_fit_overrides_line")

    op.drop_table("fit_overrides")
    with op.batch_alter_table("fit_estimates", schema=None) as batch_op:
        batch_op.drop_index("ix_fit_estimates_line")

    op.drop_table("fit_estimates")
