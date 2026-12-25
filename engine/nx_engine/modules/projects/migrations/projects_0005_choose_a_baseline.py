"""Keep the baseline, the currency and the rates of the home screen.

Revision: projects_0005
After: projects_0004
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "projects_0005"
down_revision = "projects_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "projects_home",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("baseline_model", sa.Text(), nullable=True),
        sa.Column("baseline_path", sa.Text(), nullable=True),
        sa.Column("currency", sa.Text(), nullable=True),
        sa.Column("rates", sa.JSON(), nullable=False),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_projects_home")),
    )


def downgrade() -> None:
    op.drop_table("projects_home")
