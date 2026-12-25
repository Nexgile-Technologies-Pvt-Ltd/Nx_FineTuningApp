"""Create the test sets

Revision: evaluation_0001
After: nothing
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "evaluation_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "evaluation_keys",
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("key", sa.LargeBinary(), nullable=False),
        sa.PrimaryKeyConstraint("name", name=op.f("pk_evaluation_keys")),
    )
    op.create_table(
        "evaluation_test_sets",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("latest_version", sa.BigInteger(), nullable=False),
        sa.Column("in_use_version", sa.BigInteger(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evaluation_test_sets")),
    )
    op.create_index("ix_evaluation_test_sets_line_id", "evaluation_test_sets", ["line_id"])

    op.create_table(
        "evaluation_blind_uses",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("test_set_id", sa.Text(), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("at", UtcDateTime(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=True),
        sa.Column("counted", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["test_set_id"],
            ["evaluation_test_sets.id"],
            name=op.f("fk_evaluation_blind_uses_test_set_id_evaluation_test_sets"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evaluation_blind_uses")),
    )
    op.create_index(
        "ix_evaluation_blind_uses_test_set_id", "evaluation_blind_uses", ["test_set_id"]
    )

    op.create_table(
        "evaluation_cases",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("test_set_id", sa.Text(), nullable=False),
        sa.Column("first_version", sa.BigInteger(), nullable=False),
        sa.Column("last_version", sa.BigInteger(), nullable=True),
        sa.Column("position", sa.BigInteger(), nullable=False),
        sa.Column("text", sa.Text(), nullable=True),
        sa.Column("sealed", sa.LargeBinary(), nullable=True),
        sa.Column("search_text", sa.Text(), nullable=True),
        sa.Column("fingerprint", sa.Text(), nullable=False),
        sa.Column("slice", sa.Text(), nullable=False),
        sa.Column("importance", sa.Text(), nullable=False),
        sa.Column("critical", sa.Boolean(), nullable=False),
        sa.Column("blind", sa.Boolean(), nullable=False),
        sa.Column("group_key", sa.Text(), nullable=True),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("source_ref", sa.Text(), nullable=True),
        sa.Column("source_name", sa.Text(), nullable=True),
        sa.Column("licence", sa.Text(), nullable=True),
        sa.Column("ended_as", sa.Text(), nullable=True),
        sa.Column("ended_reason", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["test_set_id"],
            ["evaluation_test_sets.id"],
            name=op.f("fk_evaluation_cases_test_set_id_evaluation_test_sets"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evaluation_cases")),
    )
    op.create_index(
        "ix_evaluation_cases_fingerprint", "evaluation_cases", ["test_set_id", "fingerprint"]
    )
    op.create_index("ix_evaluation_cases_key", "evaluation_cases", ["test_set_id", "key"])
    op.create_index(
        "ix_evaluation_cases_order", "evaluation_cases", ["test_set_id", "position", "id"]
    )

    op.create_table(
        "evaluation_test_set_versions",
        sa.Column("test_set_id", sa.Text(), nullable=False),
        sa.Column("number", sa.BigInteger(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("system_prompt", sa.Text(), nullable=True),
        sa.Column("graders", sa.JSON(), nullable=False),
        sa.Column("grader_rule", sa.Text(), nullable=False),
        sa.Column("blind_run_limit", sa.BigInteger(), nullable=False),
        sa.Column("open_cases", sa.BigInteger(), nullable=False),
        sa.Column("blind_cases", sa.BigInteger(), nullable=False),
        sa.Column("critical_cases", sa.BigInteger(), nullable=False),
        sa.Column("slices", sa.JSON(), nullable=False),
        sa.Column("overlap", sa.JSON(), nullable=True),
        sa.ForeignKeyConstraint(
            ["test_set_id"],
            ["evaluation_test_sets.id"],
            name=op.f("fk_evaluation_test_set_versions_test_set_id_evaluation_test_sets"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "test_set_id", "number", name=op.f("pk_evaluation_test_set_versions")
        ),
    )


def downgrade() -> None:
    op.drop_table("evaluation_test_set_versions")
    op.drop_index("ix_evaluation_cases_order", table_name="evaluation_cases")
    op.drop_index("ix_evaluation_cases_key", table_name="evaluation_cases")
    op.drop_index("ix_evaluation_cases_fingerprint", table_name="evaluation_cases")

    op.drop_table("evaluation_cases")
    op.drop_index("ix_evaluation_blind_uses_test_set_id", table_name="evaluation_blind_uses")

    op.drop_table("evaluation_blind_uses")
    op.drop_index("ix_evaluation_test_sets_line_id", table_name="evaluation_test_sets")

    op.drop_table("evaluation_test_sets")
    op.drop_table("evaluation_keys")
