"""Create the tables for connections and kept answers

Revision: llm_0001
After: nothing
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "llm_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "llm_answers",
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("model_version", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("reasoning", sa.Text(), nullable=True),
        sa.Column("settings_not_used", sa.Text(), nullable=False),
        sa.Column("answered_at", UtcDateTime(), nullable=False),
        sa.Column("expires_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_llm_answers")),
    )
    with op.batch_alter_table("llm_answers", schema=None) as batch_op:
        batch_op.create_index("ix_llm_answers_expires_at", ["expires_at"], unique=False)
    op.create_table(
        "llm_connections",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("base_url", sa.Text(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("max_parallel", sa.BigInteger(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("updated_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_llm_connections")),
    )
    op.create_table(
        "llm_connection_models",
        sa.Column("connection_id", sa.Text(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("service_name", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["connection_id"],
            ["llm_connections.id"],
            name=op.f("fk_llm_connection_models_connection_id_llm_connections"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("connection_id", "model_id", name=op.f("pk_llm_connection_models")),
    )


def downgrade() -> None:
    op.drop_table("llm_connection_models")
    op.drop_table("llm_connections")
    with op.batch_alter_table("llm_answers", schema=None) as batch_op:
        batch_op.drop_index("ix_llm_answers_expires_at")
    op.drop_table("llm_answers")
