"""Note which converted files hold weights of the user, so that they can be deleted.

They are now in a folder of their own. The app makes those from before again, and removes the old
ones at its next start.

Revision: serving_0008
After: serving_0007
"""

import sqlalchemy as sa
from alembic import op

revision = "serving_0008"
down_revision = "serving_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("serving_model_files", schema=None) as batch_op:
        batch_op.add_column(sa.Column("trained", sa.JSON(), server_default="[]", nullable=False))
    files = sa.table(
        "serving_model_files",
        sa.column("id", sa.String()),
        sa.column("kind", sa.String()),
        sa.column("source_digest", sa.String()),
        sa.column("trained", sa.JSON()),
    )
    bind = op.get_bind()
    adapters = sa.select(files.c.id, files.c.source_digest).where(files.c.kind == "adapter")
    for key, digest in bind.execute(adapters).all():
        bind.execute(sa.update(files).where(files.c.id == key).values(trained=[digest]))


def downgrade() -> None:
    with op.batch_alter_table("serving_model_files", schema=None) as batch_op:
        batch_op.drop_column("trained")
