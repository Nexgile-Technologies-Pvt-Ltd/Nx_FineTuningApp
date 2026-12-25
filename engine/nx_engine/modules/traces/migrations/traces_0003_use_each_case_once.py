"""Use each case once

Revision: traces_0003
After: traces_0002
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "traces_0003"
down_revision = "traces_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "traces_said",
        sa.Column("conversation_id", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("conversation_id", "key", name=op.f("pk_traces_said")),
    )
    with op.batch_alter_table("traces_said", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_traces_said_project_id_key"), ["project_id", "key"], unique=False
        )

    op.create_table(
        "traces_sample",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("wanted", sa.JSON(), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("balance_by", sa.Text(), nullable=True),
        sa.Column("seed", sa.BigInteger(), nullable=False),
        sa.Column("available", sa.BigInteger(), nullable=False),
        sa.Column("copies", sa.BigInteger(), nullable=False),
        sa.Column("parts", sa.JSON(), nullable=False),
        sa.Column("picked", sa.JSON(), nullable=False),
        sa.Column("made_by", sa.Text(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_traces_sample")),
    )
    with op.batch_alter_table("traces_sample", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_traces_sample_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "traces_text",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("numbers", sa.LargeBinary(), nullable=False),
        sa.Column("sketch", sa.LargeBinary(), nullable=False),
        sa.Column("words", sa.LargeBinary(), nullable=False),
        sa.PrimaryKeyConstraint("project_id", "key", name=op.f("pk_traces_text")),
    )
    op.create_table(
        "traces_text_band",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("band", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("project_id", "band", "key", name=op.f("pk_traces_text_band")),
    )
    op.create_table(
        "traces_view",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("wanted", sa.JSON(), nullable=False),
        sa.Column("last_days", sa.BigInteger(), nullable=True),
        sa.Column("made_by", sa.Text(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_traces_view")),
    )
    with op.batch_alter_table("traces_view", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_traces_view_project_id"), ["project_id"], unique=False)

    with op.batch_alter_table("traces_conversation", schema=None) as batch_op:
        batch_op.add_column(sa.Column("group_id", sa.Text(), server_default="", nullable=False))
        batch_op.add_column(sa.Column("side", sa.Text(), server_default="free", nullable=False))
        batch_op.add_column(sa.Column("side_at", UtcDateTime(), nullable=True))
        batch_op.add_column(sa.Column("side_by", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("used_for", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("used_at", UtcDateTime(), nullable=True))
        batch_op.add_column(sa.Column("used_by", sa.Text(), nullable=True))
        batch_op.add_column(
            sa.Column("requests", sa.BigInteger(), server_default="0", nullable=False)
        )
        batch_op.add_column(
            sa.Column("compared", sa.BigInteger(), server_default="0", nullable=False)
        )
        batch_op.create_index(
            batch_op.f("ix_traces_conversation_group_id"), ["group_id"], unique=False
        )
    # Those that are there are compared once the app runs.
    op.execute("UPDATE traces_conversation SET group_id = id, requests = 1")


def downgrade() -> None:
    with op.batch_alter_table("traces_conversation", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_traces_conversation_group_id"))
        batch_op.drop_column("compared")
        batch_op.drop_column("requests")
        batch_op.drop_column("used_by")
        batch_op.drop_column("used_at")
        batch_op.drop_column("used_for")
        batch_op.drop_column("side_by")
        batch_op.drop_column("side_at")
        batch_op.drop_column("side")
        batch_op.drop_column("group_id")

    with op.batch_alter_table("traces_view", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_traces_view_project_id"))

    op.drop_table("traces_view")
    op.drop_table("traces_text_band")
    op.drop_table("traces_text")
    with op.batch_alter_table("traces_sample", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_traces_sample_project_id"))

    op.drop_table("traces_sample")
    with op.batch_alter_table("traces_said", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_traces_said_project_id_key"))

    op.drop_table("traces_said")
