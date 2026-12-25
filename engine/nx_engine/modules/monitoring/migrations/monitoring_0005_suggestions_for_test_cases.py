"""suggestions_for_test_cases

Revision: monitoring_0005
After: monitoring_0004
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "monitoring_0005"
down_revision = "monitoring_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "monitoring_case_looks",
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("mark", sa.Text(), nullable=False),
        sa.Column("looked_at", UtcDateTime(), nullable=True),
        sa.Column("problem", sa.Text(), nullable=True),
        sa.Column("blind_cases", sa.BigInteger(), nullable=False),
        sa.Column("not_compared", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("line_id", name=op.f("pk_monitoring_case_looks")),
    )
    op.create_table(
        "monitoring_case_suggestions",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("test_set_id", sa.Text(), nullable=False),
        sa.Column("case_key", sa.Text(), nullable=True),
        sa.Column("fingerprint", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("rank", sa.Text(), nullable=False),
        sa.Column("found", sa.JSON(), nullable=False),
        sa.Column("draft", sa.JSON(), nullable=True),
        sa.Column("ask_model", sa.Text(), nullable=True),
        sa.Column("ask_model_name", sa.Text(), nullable=True),
        sa.Column("draft_problem", sa.Text(), nullable=True),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("found_at", UtcDateTime(), nullable=False),
        sa.Column("decision", sa.Text(), nullable=True),
        sa.Column("decided_by", sa.JSON(), nullable=True),
        sa.Column("decided_at", UtcDateTime(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("new_question", sa.Text(), nullable=True),
        sa.Column("new_reference", sa.Text(), nullable=True),
        sa.Column("test_set_version", sa.BigInteger(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_monitoring_case_suggestions")),
    )
    with op.batch_alter_table("monitoring_case_suggestions", schema=None) as batch_op:
        batch_op.create_index(
            "ix_monitoring_case_suggestions_line_id_state", ["line_id", "state"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("monitoring_case_suggestions", schema=None) as batch_op:
        batch_op.drop_index("ix_monitoring_case_suggestions_line_id_state")

    op.drop_table("monitoring_case_suggestions")
    op.drop_table("monitoring_case_looks")
