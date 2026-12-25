"""Keep prompts as versions, and comparisons of the cheaper options.

Revision: fit_0003
After: fit_0002
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "fit_0003"
down_revision = "fit_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "fit_comparisons",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("test_set_id", sa.Text(), nullable=False),
        sa.Column("test_set_name", sa.Text(), nullable=False),
        sa.Column("test_set_version", sa.BigInteger(), nullable=False),
        sa.Column("options", sa.JSON(), nullable=False),
        sa.Column("cancelled_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fit_comparisons")),
    )
    with op.batch_alter_table("fit_comparisons", schema=None) as batch_op:
        batch_op.create_index("ix_fit_comparisons_line", ["line_id", "id"], unique=False)

    op.create_table(
        "fit_prompts",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("number", sa.BigInteger(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("based_on", sa.Text(), nullable=True),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fit_prompts")),
    )
    with op.batch_alter_table("fit_prompts", schema=None) as batch_op:
        batch_op.create_index("uq_fit_prompts_number", ["line_id", "number"], unique=True)


def downgrade() -> None:
    with op.batch_alter_table("fit_prompts", schema=None) as batch_op:
        batch_op.drop_index("uq_fit_prompts_number")

    op.drop_table("fit_prompts")
    with op.batch_alter_table("fit_comparisons", schema=None) as batch_op:
        batch_op.drop_index("ix_fit_comparisons_line")

    op.drop_table("fit_comparisons")
