"""Versions of documents: what they say, what a person says, and the decisions

Revision: curation_0007
After: curation_0006
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "curation_0007"
down_revision = "curation_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "curation_version_answers",
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("document_version", sa.BigInteger(), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=True),
        sa.Column("version", sa.Text(), nullable=True),
        sa.Column("regions", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("answered_by", sa.Text(), nullable=False),
        sa.Column("answered_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("document_id", name=op.f("pk_curation_version_answers")),
    )
    with op.batch_alter_table("curation_version_answers", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_version_answers_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "curation_version_decisions",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("document_version", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("successor_id", sa.Text(), nullable=True),
        sa.Column("successor_version", sa.BigInteger(), nullable=True),
        sa.Column("retired_from", sa.Date(), nullable=True),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("owner_name", sa.Text(), nullable=False),
        sa.Column("entered_by", sa.Text(), nullable=False),
        sa.Column("decided_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_curation_version_decisions")),
    )
    with op.batch_alter_table("curation_version_decisions", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_version_decisions_document_id"), ["document_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_curation_version_decisions_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "curation_version_facts",
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("document_version", sa.BigInteger(), nullable=False),
        sa.Column("redaction_version", sa.Text(), nullable=False),
        sa.Column("reader", sa.BigInteger(), nullable=False),
        sa.Column("name_digest", sa.Text(), nullable=True),
        sa.Column("title_digest", sa.Text(), nullable=True),
        sa.Column("text_digest", sa.Text(), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=True),
        sa.Column("date_problem", sa.Text(), nullable=True),
        sa.Column("date_quotes", sa.JSON(), nullable=False),
        sa.Column("version", sa.Text(), nullable=True),
        sa.Column("version_quote", sa.Text(), nullable=True),
        sa.Column("regions", sa.JSON(), nullable=False),
        sa.Column("region_quotes", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("document_id", name=op.f("pk_curation_version_facts")),
    )
    with op.batch_alter_table("curation_version_facts", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_version_facts_project_id_name_digest"),
            ["project_id", "name_digest"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_curation_version_facts_project_id_title_digest"),
            ["project_id", "title_digest"],
            unique=False,
        )

    op.create_table(
        "curation_version_links",
        sa.Column("one_id", sa.Text(), nullable=False),
        sa.Column("two_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("one_id", "two_id", name=op.f("pk_curation_version_links")),
    )
    with op.batch_alter_table("curation_version_links", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_version_links_project_id"), ["project_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("curation_version_links", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_version_links_project_id"))

    op.drop_table("curation_version_links")
    with op.batch_alter_table("curation_version_facts", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_version_facts_project_id_title_digest"))
        batch_op.drop_index(batch_op.f("ix_curation_version_facts_project_id_name_digest"))

    op.drop_table("curation_version_facts")
    with op.batch_alter_table("curation_version_decisions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_version_decisions_project_id"))
        batch_op.drop_index(batch_op.f("ix_curation_version_decisions_document_id"))

    op.drop_table("curation_version_decisions")
    with op.batch_alter_table("curation_version_answers", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_version_answers_project_id"))

    op.drop_table("curation_version_answers")
