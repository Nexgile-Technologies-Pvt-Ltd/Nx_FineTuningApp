"""themes of failures

Revision: traces_0007
After: traces_0006
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "traces_0007"
down_revision = "traces_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "traces_grade",
        sa.Column("trace_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("grader", sa.Text(), nullable=False),
        sa.Column("grader_name", sa.Text(), nullable=False),
        sa.Column("is_good", sa.Boolean(), nullable=False),
        sa.Column("at", UtcDateTime(), nullable=False),
        sa.Column("doubt", sa.Text(), nullable=True),
        sa.Column("doubt_note", sa.Text(), nullable=True),
        sa.Column("doubted_by", sa.Text(), nullable=True),
        sa.Column("doubted_at", UtcDateTime(), nullable=True),
        sa.Column("answered_by", sa.Text(), nullable=True),
        sa.Column("answered_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("trace_id", name=op.f("pk_traces_grade")),
    )
    with op.batch_alter_table("traces_grade", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_traces_grade_project_id_doubt"), ["project_id", "doubt"], unique=False
        )

    op.create_table(
        "traces_grouping",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("wanted", sa.JSON(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("problem", sa.Text(), nullable=True),
        sa.Column("next_step", sa.Text(), nullable=True),
        sa.Column("done", sa.BigInteger(), nullable=False),
        sa.Column("total", sa.BigInteger(), nullable=False),
        sa.Column("failures", sa.BigInteger(), nullable=False),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("shape", sa.LargeBinary(), nullable=True),
        sa.Column("job_id", sa.Text(), nullable=True),
        sa.Column("made_by", sa.Text(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.Column("done_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_traces_grouping")),
    )
    with op.batch_alter_table("traces_grouping", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_traces_grouping_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "traces_theme",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("grouping_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("parent_id", sa.Text(), nullable=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("place", sa.BigInteger(), nullable=False),
        sa.Column("words", sa.JSON(), nullable=False),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("shape", sa.LargeBinary(), nullable=True),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column("plan", sa.Text(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("planned_by", sa.Text(), nullable=True),
        sa.Column("planned_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_traces_theme")),
    )
    with op.batch_alter_table("traces_theme", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_traces_theme_grouping_id"), ["grouping_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_traces_theme_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "traces_theme_case",
        sa.Column("theme_id", sa.Text(), nullable=False),
        sa.Column("trace_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("place", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("theme_id", "trace_id", name=op.f("pk_traces_theme_case")),
    )
    with op.batch_alter_table("traces_theme_case", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_traces_theme_case_project_id"), ["project_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_traces_theme_case_trace_id"), ["trace_id"], unique=False
        )

    op.create_table(
        "traces_vector",
        sa.Column("trace_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("numbers", sa.LargeBinary(), nullable=False),
        sa.PrimaryKeyConstraint("trace_id", name=op.f("pk_traces_vector")),
    )
    with op.batch_alter_table("traces_vector", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_traces_vector_project_id"), ["project_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("traces_vector", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_traces_vector_project_id"))

    op.drop_table("traces_vector")
    with op.batch_alter_table("traces_theme_case", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_traces_theme_case_trace_id"))
        batch_op.drop_index(batch_op.f("ix_traces_theme_case_project_id"))

    op.drop_table("traces_theme_case")
    with op.batch_alter_table("traces_theme", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_traces_theme_project_id"))
        batch_op.drop_index(batch_op.f("ix_traces_theme_grouping_id"))

    op.drop_table("traces_theme")
    with op.batch_alter_table("traces_grouping", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_traces_grouping_project_id"))

    op.drop_table("traces_grouping")
    with op.batch_alter_table("traces_grade", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_traces_grade_project_id_doubt"))

    op.drop_table("traces_grade")
