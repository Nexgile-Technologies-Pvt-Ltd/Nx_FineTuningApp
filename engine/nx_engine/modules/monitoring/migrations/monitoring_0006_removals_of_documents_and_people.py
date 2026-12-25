"""removals_of_documents_and_people

Revision: monitoring_0006
After: monitoring_0005
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "monitoring_0006"
down_revision = "monitoring_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "monitoring_removal_items",
        sa.Column("removal_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("object_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=True),
        sa.Column("place", sa.BigInteger(), nullable=False),
        sa.Column("found", sa.JSON(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("left", sa.JSON(), nullable=False),
        sa.Column("certificate_id", sa.Text(), nullable=True),
        sa.Column("at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint(
            "removal_id", "kind", "object_id", name=op.f("pk_monitoring_removal_items")
        ),
    )
    op.create_table(
        "monitoring_removals",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("request", sa.Text(), nullable=False),
        sa.Column("asked_by", sa.JSON(), nullable=False),
        sa.Column("asked_at", UtcDateTime(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("names", sa.JSON(), nullable=False),
        sa.Column("suggested", sa.JSON(), nullable=False),
        sa.Column("spellings", sa.JSON(), nullable=False),
        sa.Column("document_ids", sa.JSON(), nullable=False),
        sa.Column("kept_documents", sa.JSON(), nullable=False),
        sa.Column("notes", sa.JSON(), nullable=False),
        sa.Column("searched_at", UtcDateTime(), nullable=True),
        sa.Column("lines", sa.JSON(), nullable=False),
        sa.Column("decided_by", sa.JSON(), nullable=True),
        sa.Column("decided_at", UtcDateTime(), nullable=True),
        sa.Column("decision_reason", sa.Text(), nullable=True),
        sa.Column("risk_until", UtcDateTime(), nullable=True),
        sa.Column("waits_for", sa.Text(), nullable=True),
        sa.Column("next_step", sa.Text(), nullable=True),
        sa.Column("screen_path", sa.Text(), nullable=True),
        sa.Column("next_at", UtcDateTime(), nullable=True),
        sa.Column("began_at", UtcDateTime(), nullable=True),
        sa.Column("ended_at", UtcDateTime(), nullable=True),
        sa.Column("end_reason", sa.Text(), nullable=True),
        sa.Column("report", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_monitoring_removals")),
    )
    with op.batch_alter_table("monitoring_removals", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_monitoring_removals_project_id"), ["project_id"], unique=False
        )

    with op.batch_alter_table("monitoring_refreshes", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("without_rows", sa.JSON(), server_default="[]", nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("monitoring_refreshes", schema=None) as batch_op:
        batch_op.drop_column("without_rows")

    with op.batch_alter_table("monitoring_removals", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_monitoring_removals_project_id"))

    op.drop_table("monitoring_removals")
    op.drop_table("monitoring_removal_items")
