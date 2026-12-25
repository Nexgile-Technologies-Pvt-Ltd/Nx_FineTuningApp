"""tables for captured and imported traces

Revision: traces_0001
After: nothing
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "traces_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "traces_capture",
        sa.Column("agent_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("is_on", sa.Boolean(), nullable=False),
        sa.Column("needs_yes", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("keep_days", sa.BigInteger(), nullable=False),
        sa.Column("local_only", sa.Boolean(), nullable=False),
        sa.Column("changed_by", sa.Text(), nullable=False),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("agent_id", name=op.f("pk_traces_capture")),
    )
    with op.batch_alter_table("traces_capture", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_traces_capture_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "traces_conversation",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("agent_id", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("first_at", UtcDateTime(), nullable=False),
        sa.Column("last_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_traces_conversation")),
        sa.UniqueConstraint(
            "project_id",
            "agent_id",
            "key",
            name=op.f("uq_traces_conversation_project_id_agent_id_key"),
        ),
    )
    with op.batch_alter_table("traces_conversation", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_traces_conversation_project_id_last_at"),
            ["project_id", "last_at"],
            unique=False,
        )

    op.create_table(
        "traces_import",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("agent_id", sa.Text(), nullable=False),
        sa.Column("file_name", sa.Text(), nullable=False),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("layout", sa.Text(), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("problem", sa.Text(), nullable=True),
        sa.Column("counts", sa.JSON(), nullable=False),
        sa.Column("job_id", sa.Text(), nullable=True),
        sa.Column("made_by", sa.Text(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.Column("done_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_traces_import")),
    )
    with op.batch_alter_table("traces_import", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_traces_import_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "traces_left_out",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("agent_id", sa.Text(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("count", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint(
            "project_id", "agent_id", "day", "reason", name=op.f("pk_traces_left_out")
        ),
    )
    op.create_table(
        "traces_trace",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("agent_id", sa.Text(), nullable=False),
        sa.Column("conversation_id", sa.Text(), nullable=False),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("external_id", sa.Text(), nullable=False),
        sa.Column("import_id", sa.Text(), nullable=True),
        sa.Column("at", UtcDateTime(), nullable=False),
        sa.Column("messages", sa.JSON(), nullable=False),
        sa.Column("answer", sa.JSON(), nullable=True),
        sa.Column("tools", sa.JSON(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("is_text_only", sa.Boolean(), nullable=False),
        sa.Column("consent", sa.Text(), nullable=False),
        sa.Column("local_only", sa.Boolean(), nullable=False),
        sa.Column("keep_until", UtcDateTime(), nullable=False),
        sa.Column("withdrawn_at", UtcDateTime(), nullable=True),
        sa.Column("user_digest", sa.Text(), nullable=True),
        sa.Column("after_digest", sa.Text(), nullable=False),
        sa.Column("task", sa.Text(), nullable=True),
        sa.Column("line_id", sa.Text(), nullable=True),
        sa.Column("version_id", sa.Text(), nullable=True),
        sa.Column("policy_version_id", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("input_tokens", sa.BigInteger(), nullable=True),
        sa.Column("output_tokens", sa.BigInteger(), nullable=True),
        sa.Column("total_ms", sa.Double(), nullable=True),
        sa.Column("redactions", sa.JSON(), nullable=False),
        sa.Column("redaction_version", sa.Text(), nullable=False),
        sa.Column("language_known", sa.Boolean(), nullable=False),
        sa.Column("stored_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_traces_trace")),
        sa.UniqueConstraint(
            "project_id",
            "origin",
            "external_id",
            name=op.f("uq_traces_trace_project_id_origin_external_id"),
        ),
    )
    with op.batch_alter_table("traces_trace", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_traces_trace_agent_id_after_digest"),
            ["agent_id", "after_digest"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_traces_trace_agent_id_user_digest"),
            ["agent_id", "user_digest"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_traces_trace_conversation_id"), ["conversation_id"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_traces_trace_import_id"), ["import_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_traces_trace_keep_until"), ["keep_until"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_traces_trace_line_id_at"), ["line_id", "at"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_traces_trace_project_id_at_id"), ["project_id", "at", "id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("traces_trace", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_traces_trace_project_id_at_id"))
        batch_op.drop_index(batch_op.f("ix_traces_trace_line_id_at"))
        batch_op.drop_index(batch_op.f("ix_traces_trace_keep_until"))
        batch_op.drop_index(batch_op.f("ix_traces_trace_import_id"))
        batch_op.drop_index(batch_op.f("ix_traces_trace_conversation_id"))
        batch_op.drop_index(batch_op.f("ix_traces_trace_agent_id_user_digest"))
        batch_op.drop_index(batch_op.f("ix_traces_trace_agent_id_after_digest"))

    op.drop_table("traces_trace")
    op.drop_table("traces_left_out")
    with op.batch_alter_table("traces_import", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_traces_import_project_id"))

    op.drop_table("traces_import")
    with op.batch_alter_table("traces_conversation", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_traces_conversation_project_id_last_at"))

    op.drop_table("traces_conversation")
    with op.batch_alter_table("traces_capture", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_traces_capture_project_id"))

    op.drop_table("traces_capture")
