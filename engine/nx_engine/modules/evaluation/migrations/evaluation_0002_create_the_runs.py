"""Create the runs, their answers and their grades

Revision: evaluation_0002
After: evaluation_0001
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "evaluation_0002"
down_revision = "evaluation_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "evaluation_line_settings",
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("frontier_model_id", sa.Text(), nullable=True),
        sa.Column("frontier_prompt", sa.Text(), nullable=True),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("line_id", name=op.f("pk_evaluation_line_settings")),
    )
    op.create_table(
        "evaluation_runs",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("test_set_id", sa.Text(), nullable=False),
        sa.Column("test_set_version", sa.BigInteger(), nullable=False),
        sa.Column("version_id", sa.Text(), nullable=True),
        sa.Column("subject", sa.JSON(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("included_blind", sa.Boolean(), nullable=False),
        sa.Column("trigger", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=True),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("started_at", UtcDateTime(), nullable=True),
        sa.Column("finished_at", UtcDateTime(), nullable=True),
        sa.Column("cases_done", sa.BigInteger(), nullable=False),
        sa.Column("cases_total", sa.BigInteger(), nullable=False),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column("plan", sa.JSON(), nullable=True),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.ForeignKeyConstraint(
            ["test_set_id"],
            ["evaluation_test_sets.id"],
            name=op.f("fk_evaluation_runs_test_set_id_evaluation_test_sets"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evaluation_runs")),
        sa.UniqueConstraint("idempotency_key", name=op.f("uq_evaluation_runs_idempotency_key")),
    )
    with op.batch_alter_table("evaluation_runs", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_evaluation_runs_line_id"), ["line_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_evaluation_runs_state"), ["state"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_evaluation_runs_test_set_id"), ["test_set_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_evaluation_runs_version_id"), ["version_id"], unique=False
        )

    op.create_table(
        "evaluation_answers",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("asked_key", sa.Text(), nullable=False),
        sa.Column("case_id", sa.Text(), nullable=False),
        sa.Column("sample", sa.BigInteger(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("sealed", sa.LargeBinary(), nullable=True),
        sa.Column("problem", sa.Text(), nullable=True),
        sa.Column("model_version", sa.Text(), nullable=True),
        sa.Column("asked_at", UtcDateTime(), nullable=False),
        sa.Column("duration_ms", sa.BigInteger(), nullable=True),
        sa.Column("input_tokens", sa.BigInteger(), nullable=True),
        sa.Column("output_tokens", sa.BigInteger(), nullable=True),
        sa.Column("cost_micros", sa.BigInteger(), nullable=True),
        sa.Column("currency", sa.Text(), nullable=True),
        sa.Column("sample_data", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["evaluation_cases.id"],
            name=op.f("fk_evaluation_answers_case_id_evaluation_cases"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evaluation_answers")),
    )
    with op.batch_alter_table("evaluation_answers", schema=None) as batch_op:
        batch_op.create_index(
            "ix_evaluation_answers_asked", ["asked_key", "case_id", "sample"], unique=False
        )

    op.create_table(
        "evaluation_run_cases",
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("case_id", sa.Text(), nullable=False),
        sa.Column("position", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("slice", sa.Text(), nullable=False),
        sa.Column("critical", sa.Boolean(), nullable=False),
        sa.Column("blind", sa.Boolean(), nullable=False),
        sa.Column("group_key", sa.Text(), nullable=True),
        sa.Column("answers", sa.JSON(), nullable=False),
        sa.Column("passed_answers", sa.BigInteger(), nullable=False),
        sa.Column("disagree", sa.Boolean(), nullable=False),
        sa.Column("reused", sa.Boolean(), nullable=False),
        sa.Column("score", sa.Double(), nullable=True),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["evaluation_cases.id"],
            name=op.f("fk_evaluation_run_cases_case_id_evaluation_cases"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["evaluation_runs.id"],
            name=op.f("fk_evaluation_run_cases_run_id_evaluation_runs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("run_id", "side", "case_id", name=op.f("pk_evaluation_run_cases")),
    )
    with op.batch_alter_table("evaluation_run_cases", schema=None) as batch_op:
        batch_op.create_index(
            "ix_evaluation_run_cases_order", ["run_id", "side", "position"], unique=False
        )

    op.create_table(
        "evaluation_grades",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("answer_id", sa.Text(), nullable=False),
        sa.Column("grader_key", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("score", sa.Double(), nullable=True),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("sealed", sa.LargeBinary(), nullable=True),
        sa.Column("judge_key", sa.Text(), nullable=True),
        sa.Column("judge_version", sa.Text(), nullable=True),
        sa.Column("graded_at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["answer_id"],
            ["evaluation_answers.id"],
            name=op.f("fk_evaluation_grades_answer_id_evaluation_answers"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evaluation_grades")),
    )
    with op.batch_alter_table("evaluation_grades", schema=None) as batch_op:
        batch_op.create_index(
            "ix_evaluation_grades_answer", ["answer_id", "grader_key"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_evaluation_grades_judge_key"), ["judge_key"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("evaluation_grades", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_evaluation_grades_judge_key"))
        batch_op.drop_index("ix_evaluation_grades_answer")

    op.drop_table("evaluation_grades")
    with op.batch_alter_table("evaluation_run_cases", schema=None) as batch_op:
        batch_op.drop_index("ix_evaluation_run_cases_order")

    op.drop_table("evaluation_run_cases")
    with op.batch_alter_table("evaluation_answers", schema=None) as batch_op:
        batch_op.drop_index("ix_evaluation_answers_asked")

    op.drop_table("evaluation_answers")
    with op.batch_alter_table("evaluation_runs", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_evaluation_runs_version_id"))
        batch_op.drop_index(batch_op.f("ix_evaluation_runs_test_set_id"))
        batch_op.drop_index(batch_op.f("ix_evaluation_runs_state"))
        batch_op.drop_index(batch_op.f("ix_evaluation_runs_line_id"))

    op.drop_table("evaluation_runs")
    op.drop_table("evaluation_line_settings")
