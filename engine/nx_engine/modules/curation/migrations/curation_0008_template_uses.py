"""Which documents have a repeated paragraph, so that its text goes with the last of them

Revision: curation_0008
After: curation_0007
"""

import sqlalchemy as sa
from alembic import op

revision = "curation_0008"
down_revision = "curation_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "curation_template_uses",
        sa.Column("template_id", sa.Text(), nullable=False),
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint(
            "template_id", "document_id", name=op.f("pk_curation_template_uses")
        ),
    )
    with op.batch_alter_table("curation_template_uses", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_template_uses_document_id"), ["document_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_curation_template_uses_project_id"), ["project_id"], unique=False
        )


def downgrade() -> None:
    op.drop_table("curation_template_uses")
