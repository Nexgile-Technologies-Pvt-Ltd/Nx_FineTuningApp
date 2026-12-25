"""Keep the answers of the fit check, and the limits of its rules.

Revision: fit_0004
After: fit_0003
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "fit_0004"
down_revision = "fit_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "fit_limits",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("usable_examples", sa.BigInteger(), nullable=False),
        sa.Column("test_cases", sa.BigInteger(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("project_id", name=op.f("pk_fit_limits")),
    )
    op.create_table(
        "fit_verdicts",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("decided_at", UtcDateTime(), nullable=False),
        sa.Column("rules_version", sa.Text(), nullable=False),
        sa.Column("verdict", sa.Text(), nullable=False),
        sa.Column("headline", sa.Text(), nullable=False),
        sa.Column("facts", sa.JSON(), nullable=False),
        sa.Column("limits", sa.JSON(), nullable=False),
        sa.Column("findings", sa.JSON(), nullable=False),
        sa.Column("decided_by", sa.Text(), nullable=False),
        sa.Column("next_step", sa.JSON(), nullable=False),
        sa.Column("missing", sa.JSON(), nullable=False),
        sa.Column("warnings", sa.JSON(), nullable=False),
        sa.Column("scores", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fit_verdicts")),
    )
    with op.batch_alter_table("fit_verdicts", schema=None) as batch_op:
        batch_op.create_index("ix_fit_verdicts_line", ["line_id", "id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("fit_verdicts", schema=None) as batch_op:
        batch_op.drop_index("ix_fit_verdicts_line")

    op.drop_table("fit_verdicts")
    op.drop_table("fit_limits")
