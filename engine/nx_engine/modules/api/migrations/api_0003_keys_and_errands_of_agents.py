"""keys_and_errands_of_agents

Revision: api_0003
After: api_0002
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "api_0003"
down_revision = "api_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "api_errands",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("agent_id", sa.Text(), nullable=False),
        sa.Column("agent", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("facts", sa.JSON(), nullable=False),
        sa.Column("asked_at", UtcDateTime(), nullable=False),
        sa.Column("ends_at", UtcDateTime(), nullable=False),
        sa.Column("allowed", sa.Boolean(), nullable=True),
        sa.Column("decided_at", UtcDateTime(), nullable=True),
        sa.Column("decided_by", sa.Text(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("done_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_api_errands")),
    )
    op.create_index(op.f("ix_api_errands_agent_id"), "api_errands", ["agent_id"])
    op.create_index(op.f("ix_api_errands_project_id"), "api_errands", ["project_id"])
    with op.batch_alter_table("api_keys") as table:
        table.add_column(sa.Column("kind", sa.Text(), nullable=False, server_default="script"))


def downgrade() -> None:
    with op.batch_alter_table("api_keys") as table:
        table.drop_column("kind")
    op.drop_table("api_errands")
