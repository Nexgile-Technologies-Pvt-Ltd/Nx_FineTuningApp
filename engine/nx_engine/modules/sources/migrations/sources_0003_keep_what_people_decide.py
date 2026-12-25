"""Keep what people decide about doubtful documents

Revision: sources_0003
After: sources_0002
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "sources_0003"
down_revision = "sources_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sources_decision",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("about", sa.Text(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("settings", sa.JSON(), nullable=True),
        sa.Column("outcome", sa.Text(), nullable=True),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.Column("new_version", sa.BigInteger(), nullable=False),
        sa.Column("old_text_digest", sa.Text(), nullable=True),
        sa.Column("new_text_digest", sa.Text(), nullable=True),
        sa.Column("made_by", sa.Text(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sources_decision")),
    )
    with op.batch_alter_table("sources_decision", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_sources_decision_document_id"), ["document_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_sources_decision_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "sources_project",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("confidence_limit", sa.Double(), nullable=False),
        sa.Column("updated_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("project_id", name=op.f("pk_sources_project")),
    )
    with op.batch_alter_table("sources_document", schema=None) as batch_op:
        batch_op.add_column(sa.Column("read_again", sa.JSON(), nullable=True))

    with op.batch_alter_table("sources_version", schema=None) as batch_op:
        batch_op.add_column(sa.Column("read_digest", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("corrections_from", sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column("checked_at", UtcDateTime(), nullable=True))

    # Until now nobody could correct a text, so each one is as the parser read it.
    op.execute("UPDATE sources_version SET read_digest = text_digest")


def downgrade() -> None:
    with op.batch_alter_table("sources_version", schema=None) as batch_op:
        batch_op.drop_column("checked_at")
        batch_op.drop_column("corrections_from")
        batch_op.drop_column("read_digest")

    with op.batch_alter_table("sources_document", schema=None) as batch_op:
        batch_op.drop_column("read_again")

    op.drop_table("sources_project")
    with op.batch_alter_table("sources_decision", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_sources_decision_project_id"))
        batch_op.drop_index(batch_op.f("ix_sources_decision_document_id"))

    op.drop_table("sources_decision")
