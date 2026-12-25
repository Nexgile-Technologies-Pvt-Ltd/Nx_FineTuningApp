"""Originals of documents that are gone at their source can be deleted too

Revision: curation_0011
After: curation_0010
"""

import sqlalchemy as sa
from alembic import op

revision = "curation_0011"
down_revision = "curation_0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("curation_deleted_originals", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("in_use", sa.Boolean(), server_default=sa.text("true"), nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("curation_deleted_originals", schema=None) as batch_op:
        batch_op.drop_column("in_use")
