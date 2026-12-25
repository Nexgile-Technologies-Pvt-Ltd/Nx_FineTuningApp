"""Know files again whose names were deleted

Revision: sources_0008
After: sources_0007
"""

import sqlalchemy as sa
from alembic import op

revision = "sources_0008"
down_revision = "sources_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sources_forgotten",
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("document_id", "digest", name=op.f("pk_sources_forgotten")),
    )
    with op.batch_alter_table("sources_forgotten", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_sources_forgotten_project_id"), ["project_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("sources_forgotten", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_sources_forgotten_project_id"))

    op.drop_table("sources_forgotten")
