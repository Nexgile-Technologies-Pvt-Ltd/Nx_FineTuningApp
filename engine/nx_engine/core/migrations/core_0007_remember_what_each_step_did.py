"""Remember what each step of a migration of a team server did, for the version before

Revision: core_0007
After: core_0006
"""

import sqlalchemy as sa
from alembic import op

revision = "core_0007"
down_revision = "core_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "core_steps",
        sa.Column("revision", sa.Text(), nullable=False),
        sa.Column("module", sa.Text(), nullable=False),
        sa.Column("breaks", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("revision", name=op.f("pk_core_steps")),
    )


def downgrade() -> None:
    op.drop_table("core_steps")
