"""keep_exports

Revision: registry_0004
After: registry_0003
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "registry_0004"
down_revision = "registry_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "registry_exports",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("file_name", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("contents", sa.JSON(), nullable=False),
        sa.Column("made_by", sa.Text(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["registry_versions.id"],
            name=op.f("fk_registry_exports_version_id_registry_versions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_registry_exports")),
    )
    with op.batch_alter_table("registry_exports", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_registry_exports_version_id"), ["version_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("registry_exports", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_registry_exports_version_id"))

    op.drop_table("registry_exports")
