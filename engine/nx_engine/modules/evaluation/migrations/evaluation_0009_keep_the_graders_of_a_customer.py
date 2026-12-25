"""Keep the graders that a customer added as packages.

Revision: evaluation_0009
After: evaluation_0008
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "evaluation_0009"
down_revision = "evaluation_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "evaluation_grader_packages",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("version", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("examples", sa.BigInteger(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evaluation_grader_packages")),
        sa.UniqueConstraint(
            "project_id",
            "name",
            "version",
            name=op.f("uq_evaluation_grader_packages_project_id_name_version"),
        ),
    )
    with op.batch_alter_table("evaluation_grader_packages", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_evaluation_grader_packages_project_id"), ["project_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("evaluation_grader_packages", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_evaluation_grader_packages_project_id"))

    op.drop_table("evaluation_grader_packages")
