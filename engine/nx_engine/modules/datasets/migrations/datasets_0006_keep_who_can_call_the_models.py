"""Keep who can call the models of a line, and what a person allowed for them.

Revision: datasets_0006
After: datasets_0005
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "datasets_0006"
down_revision = "datasets_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "datasets_callers",
        sa.Column("line_id", sa.String(length=36), nullable=False),
        sa.Column("parties", sa.Text(), nullable=False),
        sa.Column("said_by", sa.Text(), nullable=False),
        sa.Column("said_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("line_id", name=op.f("pk_datasets_callers")),
        info={"projects": "line_id in projects_lines.id"},
    )
    op.create_table(
        "datasets_override",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("line_id", sa.String(length=36), nullable=False),
        sa.Column("version_id", sa.String(length=36), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("allowed", sa.Text(), nullable=False),
        sa.Column("shown", sa.Text(), nullable=False),
        sa.Column("made_by", sa.Text(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.Column("ended_by", sa.Text(), nullable=True),
        sa.Column("ended_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_datasets_override")),
        info={"projects": "line_id in projects_lines.id"},
    )
    with op.batch_alter_table("datasets_override", schema=None) as batch_op:
        batch_op.create_index("ix_datasets_override_line_id", ["line_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("datasets_override", schema=None) as batch_op:
        batch_op.drop_index("ix_datasets_override_line_id")

    op.drop_table("datasets_override")
    op.drop_table("datasets_callers")
