"""Give saved columns a project. Those that are there keep an empty one.

Revision: fit_0008
After: fit_0007
"""

import sqlalchemy as sa
from alembic import op

revision = "fit_0008"
down_revision = "fit_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("fit_usage_mappings", schema=None) as batch_op:
        batch_op.add_column(sa.Column("project_id", sa.Text(), nullable=True))
        batch_op.drop_constraint(batch_op.f("uq_fit_usage_mappings_name"), type_="unique")
        batch_op.create_unique_constraint(
            batch_op.f("uq_fit_usage_mappings_project_id_name"), ["project_id", "name"]
        )


def downgrade() -> None:
    with op.batch_alter_table("fit_usage_mappings", schema=None) as batch_op:
        batch_op.drop_constraint(
            batch_op.f("uq_fit_usage_mappings_project_id_name"), type_="unique"
        )
        batch_op.create_unique_constraint(batch_op.f("uq_fit_usage_mappings_name"), ["name"])
        batch_op.drop_column("project_id")
