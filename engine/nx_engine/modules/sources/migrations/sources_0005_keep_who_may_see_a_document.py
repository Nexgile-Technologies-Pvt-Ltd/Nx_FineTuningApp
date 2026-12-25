"""Keep who may see a document

Revision: sources_0005
After: sources_0004
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "sources_0005"
down_revision = "sources_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sources_access",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("gates", sa.JSON(), nullable=False),
        sa.Column("by_hand", sa.Boolean(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sources_access")),
    )
    with op.batch_alter_table("sources_access", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_sources_access_source_id_digest"), ["source_id", "digest"], unique=True
        )

    op.create_table(
        "sources_identity",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("mail", sa.Text(), nullable=True),
        sa.Column("login_id", sa.Text(), nullable=True),
        sa.Column("members", sa.JSON(), nullable=True),
        sa.Column("gone_at", UtcDateTime(), nullable=True),
        sa.Column("seen_at", UtcDateTime(), nullable=False),
        sa.Column("matched_login", sa.Text(), nullable=True),
        sa.Column("matched_by", sa.Text(), nullable=True),
        sa.Column("matched_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sources_identity")),
    )
    with op.batch_alter_table("sources_identity", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_sources_identity_source_id_kind_key"),
            ["source_id", "kind", "key"],
            unique=True,
        )

    with op.batch_alter_table("sources_document", schema=None) as batch_op:
        batch_op.add_column(sa.Column("access_id", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("access_checked_at", UtcDateTime(), nullable=True))
        batch_op.add_column(sa.Column("access_note", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("access_before_id", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("access_narrowed_at", UtcDateTime(), nullable=True))
        batch_op.create_index(
            batch_op.f("ix_sources_document_access_id"), ["access_id"], unique=False
        )

    with op.batch_alter_table("sources_source", schema=None) as batch_op:
        batch_op.add_column(sa.Column("sharing", sa.JSON(), server_default="{}", nullable=False))


def downgrade() -> None:
    with op.batch_alter_table("sources_source", schema=None) as batch_op:
        batch_op.drop_column("sharing")

    with op.batch_alter_table("sources_document", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_sources_document_access_id"))
        batch_op.drop_column("access_narrowed_at")
        batch_op.drop_column("access_before_id")
        batch_op.drop_column("access_note")
        batch_op.drop_column("access_checked_at")
        batch_op.drop_column("access_id")

    with op.batch_alter_table("sources_identity", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_sources_identity_source_id_kind_key"))

    op.drop_table("sources_identity")
    with op.batch_alter_table("sources_access", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_sources_access_source_id_digest"))

    op.drop_table("sources_access")
