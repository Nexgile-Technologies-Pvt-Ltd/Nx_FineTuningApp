"""hold_a_version_back

Revision: registry_0007
After: registry_0006
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "registry_0007"
down_revision = "registry_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("registry_versions", schema=None) as batch_op:
        batch_op.add_column(sa.Column("held_since", UtcDateTime(), nullable=True))
        batch_op.add_column(sa.Column("held_reason", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("held_by_kind", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("held_by_name", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("registry_versions", schema=None) as batch_op:
        batch_op.drop_column("held_by_name")
        batch_op.drop_column("held_by_kind")
        batch_op.drop_column("held_reason")
        batch_op.drop_column("held_since")
