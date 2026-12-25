"""Keep probes of what a base model knows, and the model lines where they do not matter.

Revision: fit_0006
After: fit_0005
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "fit_0006"
down_revision = "fit_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "fit_probe_marks",
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("marked_by", sa.Text(), nullable=False),
        sa.Column("marked_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("line_id", name=op.f("pk_fit_probe_marks")),
    )
    op.create_table(
        "fit_probes",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("dataset_version_id", sa.Text(), nullable=False),
        sa.Column("dataset_name", sa.Text(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("model_name", sa.Text(), nullable=False),
        sa.Column("test_set_id", sa.Text(), nullable=False),
        sa.Column("test_set_name", sa.Text(), nullable=False),
        sa.Column("test_set_version", sa.BigInteger(), nullable=False),
        sa.Column("answers", sa.BigInteger(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("started_at", UtcDateTime(), nullable=False),
        sa.Column("started_by", sa.Text(), nullable=False),
        sa.Column("ended_at", UtcDateTime(), nullable=True),
        sa.Column("problem", sa.Text(), nullable=True),
        sa.Column("next_step", sa.Text(), nullable=True),
        sa.Column("rows_in_version", sa.BigInteger(), nullable=False),
        sa.Column("can_ask", sa.BigInteger(), nullable=False),
        sa.Column("left_out", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fit_probes")),
    )
    with op.batch_alter_table("fit_probes", schema=None) as batch_op:
        batch_op.create_index("ix_fit_probes_line", ["line_id", "id"], unique=False)

    op.create_table(
        "fit_probe_rows",
        sa.Column("probe_id", sa.Text(), nullable=False),
        sa.Column("place", sa.BigInteger(), nullable=False),
        sa.Column("position", sa.BigInteger(), nullable=False),
        sa.Column("row_id", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=True),
        sa.Column("answers", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(
            ["probe_id"],
            ["fit_probes.id"],
            name=op.f("fk_fit_probe_rows_probe_id_fit_probes"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("probe_id", "place", name=op.f("pk_fit_probe_rows")),
    )


def downgrade() -> None:
    op.drop_table("fit_probe_rows")
    with op.batch_alter_table("fit_probes", schema=None) as batch_op:
        batch_op.drop_index("ix_fit_probes_line")

    op.drop_table("fit_probes")
    op.drop_table("fit_probe_marks")
