"""Keep how long the rows of a dataset are for a base model.

Revision: projects_0003
After: projects_0002
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "projects_0003"
down_revision = "projects_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "projects_token_counts",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("version_digest", sa.Text(), nullable=True),
        sa.Column("tokenizer_digest", sa.Text(), nullable=False),
        sa.Column("rows_total", sa.BigInteger(), nullable=False),
        sa.Column("step", sa.BigInteger(), nullable=False),
        sa.Column("is_exact", sa.Boolean(), nullable=False),
        sa.Column("refused", sa.JSON(), nullable=False),
        sa.Column("lengths", sa.LargeBinary(), nullable=False),
        sa.Column("counted_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_projects_token_counts")),
        sa.UniqueConstraint(
            "version_id", "model_id", name=op.f("uq_projects_token_counts_version_id_model_id")
        ),
    )


def downgrade() -> None:
    op.drop_table("projects_token_counts")
