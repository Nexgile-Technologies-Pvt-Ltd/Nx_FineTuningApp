"""Keep how a model reads a short chat, to compare it with the model server

Revision: serving_0009
After: serving_0008
"""

import sqlalchemy as sa
from alembic import op

revision = "serving_0009"
down_revision = "serving_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("serving_model_files", schema=None) as batch_op:
        batch_op.add_column(sa.Column("reads", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("serving_model_files", schema=None) as batch_op:
        batch_op.drop_column("reads")
