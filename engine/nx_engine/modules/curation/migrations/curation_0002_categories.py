"""Tables for settings, categories, folder rules, assignments and labels

Revision: curation_0002
After: curation_0001
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "curation_0002"
down_revision = "curation_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "curation_assignments",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("document_version", sa.BigInteger(), nullable=False),
        sa.Column("present", sa.Boolean(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("category_id", sa.Text(), nullable=True),
        sa.Column("decided_by", sa.Text(), nullable=True),
        sa.Column("review_reason", sa.Text(), nullable=True),
        sa.Column("first_category_id", sa.Text(), nullable=True),
        sa.Column("confidence", sa.Double(), nullable=True),
        sa.Column("second_category_id", sa.Text(), nullable=True),
        sa.Column("second_confidence", sa.Double(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("evidence_start", sa.BigInteger(), nullable=True),
        sa.Column("evidence_end", sa.BigInteger(), nullable=True),
        sa.Column("model_id", sa.Text(), nullable=True),
        sa.Column("model_version", sa.Text(), nullable=True),
        sa.Column("asked_with", sa.Text(), nullable=True),
        sa.Column("updated_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_curation_assignments")),
        sa.UniqueConstraint("document_id", name=op.f("uq_curation_assignments_document_id")),
    )
    with op.batch_alter_table("curation_assignments", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_assignments_project_id_category_id"),
            ["project_id", "category_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_curation_assignments_project_id_present_status"),
            ["project_id", "present", "status"],
            unique=False,
        )

    op.create_table(
        "curation_categories",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("ended_at", UtcDateTime(), nullable=True),
        sa.Column("merged_into", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_curation_categories")),
    )
    with op.batch_alter_table("curation_categories", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_categories_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "curation_folder_rules",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("folder", sa.Text(), nullable=False),
        sa.Column("category_id", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_curation_folder_rules")),
        sa.UniqueConstraint(
            "project_id", "folder", name=op.f("uq_curation_folder_rules_project_id_folder")
        ),
    )
    op.create_table(
        "curation_labels",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("category_id", sa.Text(), nullable=True),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("labelled_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_curation_labels")),
        sa.UniqueConstraint("document_id", name=op.f("uq_curation_labels_document_id")),
    )
    with op.batch_alter_table("curation_labels", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_labels_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "curation_settings",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("step", sa.Text(), nullable=False),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.Column("updated_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("project_id", "step", name=op.f("pk_curation_settings")),
    )


def downgrade() -> None:
    op.drop_table("curation_settings")
    with op.batch_alter_table("curation_labels", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_labels_project_id"))

    op.drop_table("curation_labels")
    op.drop_table("curation_folder_rules")
    with op.batch_alter_table("curation_categories", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_categories_project_id"))

    op.drop_table("curation_categories")
    with op.batch_alter_table("curation_assignments", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_assignments_project_id_present_status"))
        batch_op.drop_index(batch_op.f("ix_curation_assignments_project_id_category_id"))

    op.drop_table("curation_assignments")
