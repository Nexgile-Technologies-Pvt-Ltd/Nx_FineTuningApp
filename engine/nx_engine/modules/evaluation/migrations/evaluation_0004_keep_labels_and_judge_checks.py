"""Keep the labels of people, and what judges say about the same answers

Revision: evaluation_0004
After: evaluation_0003
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "evaluation_0004"
down_revision = "evaluation_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "evaluation_judge_checks",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("test_set_id", sa.Text(), nullable=False),
        sa.Column("judge_key", sa.Text(), nullable=False),
        sa.Column("grader", sa.JSON(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=True),
        sa.Column("line_id", sa.Text(), nullable=True),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("problem", sa.Text(), nullable=True),
        sa.Column("done", sa.BigInteger(), nullable=False),
        sa.Column("total", sa.BigInteger(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("ended_at", UtcDateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["test_set_id"],
            ["evaluation_test_sets.id"],
            name=op.f("fk_evaluation_judge_checks_test_set_id_evaluation_test_sets"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evaluation_judge_checks")),
    )
    with op.batch_alter_table("evaluation_judge_checks", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_evaluation_judge_checks_state"), ["state"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_evaluation_judge_checks_test_set_id"), ["test_set_id"], unique=False
        )

    op.create_table(
        "evaluation_labels",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("test_set_id", sa.Text(), nullable=False),
        sa.Column("rule", sa.Text(), nullable=False),
        sa.Column("answer_id", sa.Text(), nullable=False),
        sa.Column("case_id", sa.Text(), nullable=False),
        sa.Column("slice", sa.Text(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("place", sa.BigInteger(), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("labelled_by", sa.Text(), nullable=True),
        sa.Column("labelled_at", UtcDateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["answer_id"],
            ["evaluation_answers.id"],
            name=op.f("fk_evaluation_labels_answer_id_evaluation_answers"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["evaluation_cases.id"],
            name=op.f("fk_evaluation_labels_case_id_evaluation_cases"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["test_set_id"],
            ["evaluation_test_sets.id"],
            name=op.f("fk_evaluation_labels_test_set_id_evaluation_test_sets"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evaluation_labels")),
        sa.UniqueConstraint("rule", "answer_id", name=op.f("uq_evaluation_labels_rule_answer_id")),
    )
    with op.batch_alter_table("evaluation_labels", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_evaluation_labels_answer_id"), ["answer_id"], unique=False
        )
        batch_op.create_index(
            "ix_evaluation_labels_order", ["test_set_id", "rule", "place"], unique=False
        )

    op.create_table(
        "evaluation_judge_verdicts",
        sa.Column("label_id", sa.Text(), nullable=False),
        sa.Column("judge_key", sa.Text(), nullable=False),
        sa.Column("judge_version", sa.Text(), nullable=False),
        sa.Column("form", sa.Text(), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["label_id"],
            ["evaluation_labels.id"],
            name=op.f("fk_evaluation_judge_verdicts_label_id_evaluation_labels"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "label_id",
            "judge_key",
            "judge_version",
            "form",
            name=op.f("pk_evaluation_judge_verdicts"),
        ),
    )
    with op.batch_alter_table("evaluation_judge_verdicts", schema=None) as batch_op:
        batch_op.create_index(
            "ix_evaluation_judge_verdicts_judge", ["judge_key", "at"], unique=False
        )

    with op.batch_alter_table("evaluation_grades", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_evaluation_grades_judge_key"))
        batch_op.create_index("ix_evaluation_grades_judge", ["judge_key", "id"], unique=False)

    with op.batch_alter_table("evaluation_runs", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("to_count_again", sa.Boolean(), server_default=sa.false(), nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("evaluation_runs", schema=None) as batch_op:
        batch_op.drop_column("to_count_again")

    with op.batch_alter_table("evaluation_grades", schema=None) as batch_op:
        batch_op.drop_index("ix_evaluation_grades_judge")
        batch_op.create_index(
            batch_op.f("ix_evaluation_grades_judge_key"), ["judge_key"], unique=False
        )

    with op.batch_alter_table("evaluation_judge_verdicts", schema=None) as batch_op:
        batch_op.drop_index("ix_evaluation_judge_verdicts_judge")

    op.drop_table("evaluation_judge_verdicts")
    with op.batch_alter_table("evaluation_labels", schema=None) as batch_op:
        batch_op.drop_index("ix_evaluation_labels_order")
        batch_op.drop_index(batch_op.f("ix_evaluation_labels_answer_id"))

    op.drop_table("evaluation_labels")
    with op.batch_alter_table("evaluation_judge_checks", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_evaluation_judge_checks_test_set_id"))
        batch_op.drop_index(batch_op.f("ix_evaluation_judge_checks_state"))

    op.drop_table("evaluation_judge_checks")
