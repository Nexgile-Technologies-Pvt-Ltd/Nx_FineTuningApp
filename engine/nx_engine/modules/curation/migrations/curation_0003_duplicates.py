"""Tables for copies: fingerprints, pairs, groups, removals and parts of templates

Revision: curation_0003
After: curation_0002
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "curation_0003"
down_revision = "curation_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "curation_duplicate_clusters",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("number", sa.BigInteger(), nullable=False),
        sa.Column("kept_document_id", sa.Text(), nullable=False),
        sa.Column("kept_because", sa.Text(), nullable=False),
        sa.Column("weakest_one_id", sa.Text(), nullable=False),
        sa.Column("weakest_two_id", sa.Text(), nullable=False),
        sa.Column("weakest_likeness", sa.Double(), nullable=False),
        sa.Column("weakest_scale", sa.Text(), nullable=False),
        sa.Column("member_count", sa.BigInteger(), nullable=False),
        sa.Column("suggested_count", sa.BigInteger(), nullable=False),
        sa.Column("look_count", sa.BigInteger(), nullable=False),
        sa.Column("removed_count", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_curation_duplicate_clusters")),
    )
    with op.batch_alter_table("curation_duplicate_clusters", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_duplicate_clusters_project_id_number"),
            ["project_id", "number"],
            unique=False,
        )

    op.create_table(
        "curation_duplicate_keeps",
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("document_id", name=op.f("pk_curation_duplicate_keeps")),
    )
    with op.batch_alter_table("curation_duplicate_keeps", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_duplicate_keeps_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "curation_duplicate_members",
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("cluster_id", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("look_because", sa.Text(), nullable=True),
        sa.Column("same_text", sa.Boolean(), nullable=False),
        sa.Column("overlap", sa.Double(), nullable=True),
        sa.Column("meaning", sa.Double(), nullable=True),
        sa.PrimaryKeyConstraint("document_id", name=op.f("pk_curation_duplicate_members")),
    )
    with op.batch_alter_table("curation_duplicate_members", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_duplicate_members_cluster_id"), ["cluster_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_curation_duplicate_members_project_id_state"),
            ["project_id", "state"],
            unique=False,
        )

    op.create_table(
        "curation_duplicate_pairs",
        sa.Column("one_id", sa.Text(), nullable=False),
        sa.Column("two_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("same_text", sa.Boolean(), nullable=False),
        sa.Column("overlap", sa.Double(), nullable=True),
        sa.Column("meaning", sa.Double(), nullable=True),
        sa.PrimaryKeyConstraint("one_id", "two_id", name=op.f("pk_curation_duplicate_pairs")),
    )
    with op.batch_alter_table("curation_duplicate_pairs", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_duplicate_pairs_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "curation_duplicate_removals",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("batch_id", sa.Text(), nullable=False),
        sa.Column("cluster_id", sa.Text(), nullable=False),
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("kept_document_id", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("undone_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_curation_duplicate_removals")),
    )
    with op.batch_alter_table("curation_duplicate_removals", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_duplicate_removals_batch_id"), ["batch_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_curation_duplicate_removals_document_id"), ["document_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_curation_duplicate_removals_project_id_undone_at"),
            ["project_id", "undone_at"],
            unique=False,
        )

    op.create_table(
        "curation_fingerprints",
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("document_version", sa.BigInteger(), nullable=False),
        sa.Column("word_count", sa.BigInteger(), nullable=False),
        sa.Column("language", sa.Text(), nullable=True),
        sa.Column("text_digest", sa.Text(), nullable=False),
        sa.Column("numbers_digest", sa.Text(), nullable=False),
        sa.Column("negations_digest", sa.Text(), nullable=False),
        sa.Column("signature", sa.LargeBinary(), nullable=False),
        sa.PrimaryKeyConstraint("document_id", name=op.f("pk_curation_fingerprints")),
    )
    with op.batch_alter_table("curation_fingerprints", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_fingerprints_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "curation_template_parts",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("document_count", sa.BigInteger(), nullable=False),
        sa.Column("ignored", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_curation_template_parts")),
        sa.UniqueConstraint(
            "project_id", "digest", name=op.f("uq_curation_template_parts_project_id_digest")
        ),
    )
    op.create_table(
        "curation_vectors",
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("text_digest", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.PrimaryKeyConstraint("document_id", name=op.f("pk_curation_vectors")),
    )
    with op.batch_alter_table("curation_vectors", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_vectors_project_id"), ["project_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("curation_vectors", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_vectors_project_id"))

    op.drop_table("curation_vectors")
    op.drop_table("curation_template_parts")
    with op.batch_alter_table("curation_fingerprints", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_fingerprints_project_id"))

    op.drop_table("curation_fingerprints")
    with op.batch_alter_table("curation_duplicate_removals", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_duplicate_removals_project_id_undone_at"))
        batch_op.drop_index(batch_op.f("ix_curation_duplicate_removals_document_id"))
        batch_op.drop_index(batch_op.f("ix_curation_duplicate_removals_batch_id"))

    op.drop_table("curation_duplicate_removals")
    with op.batch_alter_table("curation_duplicate_pairs", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_duplicate_pairs_project_id"))

    op.drop_table("curation_duplicate_pairs")
    with op.batch_alter_table("curation_duplicate_members", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_duplicate_members_project_id_state"))
        batch_op.drop_index(batch_op.f("ix_curation_duplicate_members_cluster_id"))

    op.drop_table("curation_duplicate_members")
    with op.batch_alter_table("curation_duplicate_keeps", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_duplicate_keeps_project_id"))

    op.drop_table("curation_duplicate_keeps")
    with op.batch_alter_table("curation_duplicate_clusters", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_duplicate_clusters_project_id_number"))

    op.drop_table("curation_duplicate_clusters")
