"""Vaults of the customer, and references to them (E20.8)

Revision: security_0008
After: security_0007
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "security_0008"
down_revision = "security_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "security_vaults",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=True),
        sa.Column("settings", sa.Text(), nullable=False),
        sa.Column("added_at", UtcDateTime(), nullable=False),
        sa.Column("answered_at", UtcDateTime(), nullable=False),
        sa.Column("failing_since", UtcDateTime(), nullable=True),
        sa.Column("problem", sa.Text(), nullable=True),
        sa.Column("next_step", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_security_vaults")),
        sa.UniqueConstraint("name", name=op.f("uq_security_vaults_name")),
    )
    with op.batch_alter_table("security_secrets", schema=None) as batch_op:
        batch_op.add_column(sa.Column("reference", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("security_secrets", schema=None) as batch_op:
        batch_op.drop_column("reference")
    op.drop_table("security_vaults")
