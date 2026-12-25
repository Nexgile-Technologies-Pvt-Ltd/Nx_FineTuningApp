"""Documents whose original the user deleted

Revision: curation_0006
After: curation_0005
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "curation_0006"
down_revision = "curation_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "curation_deleted_originals",
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("deleted_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("document_id", name=op.f("pk_curation_deleted_originals")),
    )
    with op.batch_alter_table("curation_deleted_originals", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_deleted_originals_project_id"), ["project_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("curation_deleted_originals", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_deleted_originals_project_id"))

    op.drop_table("curation_deleted_originals")
