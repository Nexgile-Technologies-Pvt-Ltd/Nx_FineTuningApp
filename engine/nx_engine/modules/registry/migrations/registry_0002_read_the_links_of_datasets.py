"""read_the_links_of_datasets

Revision: registry_0002
After: registry_0001
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "registry_0002"
down_revision = "registry_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "registry_dataset_index",
        sa.Column("dataset_version_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("number", sa.BigInteger(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("row_count", sa.BigInteger(), nullable=False),
        sa.Column("rows_without_source", sa.BigInteger(), nullable=False),
        sa.Column("teachers", sa.JSON(), nullable=False),
        sa.Column("indexed_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("dataset_version_id", name=op.f("pk_registry_dataset_index")),
    )
    op.create_table(
        "registry_link_checks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("checked_at", UtcDateTime(), nullable=False),
        sa.Column("versions", sa.BigInteger(), nullable=False),
        sa.Column("datasets", sa.BigInteger(), nullable=False),
        sa.Column("documents", sa.BigInteger(), nullable=False),
        sa.Column("gaps", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_registry_link_checks")),
    )
    op.create_table(
        "registry_dataset_parts",
        sa.Column("dataset_version_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("object_version", sa.Text(), nullable=True),
        sa.Column("digest", sa.Text(), nullable=True),
        sa.Column("parent_id", sa.Text(), nullable=True),
        sa.Column("row_count", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["dataset_version_id"],
            ["registry_dataset_index.dataset_version_id"],
            name=op.f("fk_registry_dataset_parts_dataset_version_id_registry_dataset_index"),
        ),
        sa.PrimaryKeyConstraint(
            "dataset_version_id", "kind", "id", name=op.f("pk_registry_dataset_parts")
        ),
    )
    with op.batch_alter_table("registry_dataset_parts", schema=None) as batch_op:
        batch_op.create_index("ix_registry_dataset_parts_id", ["id", "kind"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("registry_dataset_parts", schema=None) as batch_op:
        batch_op.drop_index("ix_registry_dataset_parts_id")

    op.drop_table("registry_dataset_parts")
    op.drop_table("registry_link_checks")
    op.drop_table("registry_dataset_index")
