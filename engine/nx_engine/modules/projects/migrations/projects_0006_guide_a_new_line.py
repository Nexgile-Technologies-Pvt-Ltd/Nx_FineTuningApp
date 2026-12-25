"""Mark the practice project, and keep what the guide cannot see by itself.

Revision: projects_0006
After: projects_0005
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "projects_0006"
down_revision = "projects_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "projects_projects",
        sa.Column("is_sample", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.create_table(
        "projects_guides",
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("starts_from", sa.Text(), nullable=True),
        sa.Column("is_open", sa.Boolean(), nullable=False),
        sa.Column("said", sa.JSON(), nullable=False),
        sa.Column("started_at", UtcDateTime(), nullable=False),
        sa.Column("opened_at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["line_id"],
            ["projects_lines.id"],
            name=op.f("fk_projects_guides_line_id_projects_lines"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("line_id", name=op.f("pk_projects_guides")),
    )


def downgrade() -> None:
    op.drop_table("projects_guides")
    op.drop_column("projects_projects", "is_sample")
