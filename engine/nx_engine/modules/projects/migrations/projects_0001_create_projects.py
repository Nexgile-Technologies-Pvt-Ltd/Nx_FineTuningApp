"""Create projects, model lines and the run log

Revision: projects_0001
After: nothing
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "projects_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "projects_projects",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("name_key", sa.Text(), nullable=False),
        sa.Column("business_unit", sa.Text(), nullable=False),
        sa.Column("owner_name", sa.Text(), nullable=False),
        sa.Column("cost_centre", sa.Text(), nullable=True),
        sa.Column("budget_micros", sa.BigInteger(), nullable=True),
        sa.Column("budget_currency", sa.Text(), nullable=True),
        sa.Column("data_folder", sa.Text(), nullable=True),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("updated_at", UtcDateTime(), nullable=False),
        sa.Column("archived_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_projects_projects")),
        sa.UniqueConstraint("name_key", name=op.f("uq_projects_projects_name_key")),
    )
    op.create_table(
        "projects_lines",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("name_key", sa.Text(), nullable=False),
        sa.Column("task_description", sa.Text(), nullable=False),
        sa.Column("owner_name", sa.Text(), nullable=False),
        sa.Column("stage", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("updated_at", UtcDateTime(), nullable=False),
        sa.Column("archived_at", UtcDateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects_projects.id"],
            name=op.f("fk_projects_lines_project_id_projects_projects"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_projects_lines")),
        sa.UniqueConstraint(
            "project_id", "name_key", name=op.f("uq_projects_lines_project_id_name_key")
        ),
    )
    op.create_table(
        "projects_log",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("stage", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("trigger_kind", sa.Text(), nullable=False),
        sa.Column("trigger_name", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=True),
        sa.Column("job_id", sa.Text(), nullable=True),
        sa.Column("result_path", sa.Text(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["line_id"],
            ["projects_lines.id"],
            name=op.f("fk_projects_log_line_id_projects_lines"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_projects_log")),
    )
    with op.batch_alter_table("projects_log", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_projects_log_line_id_id"), ["line_id", "id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_projects_log_line_id_run_id"), ["line_id", "run_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("projects_log", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_projects_log_line_id_run_id"))
        batch_op.drop_index(batch_op.f("ix_projects_log_line_id_id"))

    op.drop_table("projects_log")
    op.drop_table("projects_lines")
    op.drop_table("projects_projects")
