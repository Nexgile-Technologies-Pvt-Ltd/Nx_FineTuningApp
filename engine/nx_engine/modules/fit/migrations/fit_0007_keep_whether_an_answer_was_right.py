"""Keep whether an answer was right, worked out once after its check date.

Revision: fit_0007
After: fit_0006
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "fit_0007"
down_revision = "fit_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "fit_reviews",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("verdict_id", sa.Text(), nullable=False),
        sa.Column("rules_version", sa.Text(), nullable=False),
        sa.Column("checked_at", UtcDateTime(), nullable=False),
        sa.Column("case_group", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("expected", sa.JSON(), nullable=False),
        sa.Column("measured", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fit_reviews")),
        sa.UniqueConstraint("verdict_id", name=op.f("uq_fit_reviews_verdict_id")),
    )
    with op.batch_alter_table("fit_reviews", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_fit_reviews_line_id"), ["line_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_fit_reviews_project_id"), ["project_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("fit_reviews", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_fit_reviews_project_id"))
        batch_op.drop_index(batch_op.f("ix_fit_reviews_line_id"))

    op.drop_table("fit_reviews")
