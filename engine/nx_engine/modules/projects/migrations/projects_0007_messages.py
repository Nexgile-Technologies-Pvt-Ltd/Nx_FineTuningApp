"""Messages by email, Slack, Teams and webhook: channels, rules, and what was sent.

Revision: projects_0007
After: projects_0006
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "projects_0007"
down_revision = "projects_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "projects_message_channels",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("is_on", sa.Boolean(), nullable=False),
        sa.Column("failures", sa.BigInteger(), nullable=False),
        sa.Column("failing_since", UtcDateTime(), nullable=True),
        sa.Column("is_stopped", sa.Boolean(), nullable=False),
        sa.Column("next_try_at", UtcDateTime(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("next_step", sa.Text(), nullable=True),
        sa.Column("last_sent_at", UtcDateTime(), nullable=True),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("updated_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_projects_message_channels")),
        info={"projects": "shared: only routes that need a role for every project show it"},
    )
    op.create_table(
        "projects_message_heard",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("event_id", sa.BigInteger(), nullable=False),
        sa.Column("at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_projects_message_heard")),
        info={"projects": "shared: the number of the last event"},
    )
    op.create_table(
        "projects_message_rules",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("channel_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=True),
        sa.Column("person_id", sa.Text(), nullable=True),
        sa.Column("person_name", sa.Text(), nullable=False),
        sa.Column("address", sa.Text(), nullable=False),
        sa.Column("about", sa.JSON(), nullable=False),
        sa.Column("time_zone", sa.Text(), nullable=False),
        sa.Column("quiet_from", sa.Text(), nullable=True),
        sa.Column("quiet_until", sa.Text(), nullable=True),
        sa.Column("summary_at", sa.Text(), nullable=True),
        sa.Column("is_on", sa.Boolean(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("updated_at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["channel_id"],
            ["projects_message_channels.id"],
            name=op.f("fk_projects_message_rules_channel_id_projects_message_channels"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects_projects.id"],
            name=op.f("fk_projects_message_rules_project_id_projects_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_projects_message_rules")),
    )
    with op.batch_alter_table("projects_message_rules", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_projects_message_rules_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "projects_messages",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("channel_id", sa.Text(), nullable=False),
        sa.Column("address", sa.Text(), nullable=False),
        sa.Column("person_name", sa.Text(), nullable=False),
        sa.Column("content", sa.JSON(), nullable=False),
        sa.Column("count", sa.BigInteger(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("next_step", sa.Text(), nullable=True),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("first_tried_at", UtcDateTime(), nullable=True),
        sa.Column("ended_at", UtcDateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["channel_id"],
            ["projects_message_channels.id"],
            name=op.f("fk_projects_messages_channel_id_projects_message_channels"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_projects_messages")),
        info={"projects": "shared: only routes that need a role for every project show it"},
    )
    with op.batch_alter_table("projects_messages", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_projects_messages_channel_id_address_state"),
            ["channel_id", "address", "state"],
            unique=False,
        )

    op.create_table(
        "projects_happenings",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("about", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=True),
        sa.Column("line_id", sa.Text(), nullable=True),
        sa.Column("at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["line_id"],
            ["projects_lines.id"],
            name=op.f("fk_projects_happenings_line_id_projects_lines"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects_projects.id"],
            name=op.f("fk_projects_happenings_project_id_projects_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_projects_happenings")),
        sa.UniqueConstraint("key", name=op.f("uq_projects_happenings_key")),
    )
    with op.batch_alter_table("projects_happenings", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_projects_happenings_at"), ["at"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_projects_happenings_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "projects_deliveries",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("happening_id", sa.Text(), nullable=False),
        sa.Column("channel_id", sa.Text(), nullable=False),
        sa.Column("rule_id", sa.Text(), nullable=False),
        sa.Column("address", sa.Text(), nullable=False),
        sa.Column("due_at", UtcDateTime(), nullable=False),
        sa.Column("message_id", sa.Text(), nullable=True),
        sa.Column("left_out_because", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["channel_id"],
            ["projects_message_channels.id"],
            name=op.f("fk_projects_deliveries_channel_id_projects_message_channels"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["happening_id"],
            ["projects_happenings.id"],
            name=op.f("fk_projects_deliveries_happening_id_projects_happenings"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["projects_messages.id"],
            name=op.f("fk_projects_deliveries_message_id_projects_messages"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["rule_id"],
            ["projects_message_rules.id"],
            name=op.f("fk_projects_deliveries_rule_id_projects_message_rules"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_projects_deliveries")),
        sa.UniqueConstraint(
            "happening_id",
            "channel_id",
            "address",
            name=op.f("uq_projects_deliveries_happening_id_channel_id_address"),
        ),
    )
    with op.batch_alter_table("projects_deliveries", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_projects_deliveries_channel_id_message_id"),
            ["channel_id", "message_id"],
            unique=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("projects_deliveries", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_projects_deliveries_channel_id_message_id"))

    op.drop_table("projects_deliveries")
    with op.batch_alter_table("projects_happenings", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_projects_happenings_project_id"))
        batch_op.drop_index(batch_op.f("ix_projects_happenings_at"))

    op.drop_table("projects_happenings")
    with op.batch_alter_table("projects_messages", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_projects_messages_channel_id_address_state"))

    op.drop_table("projects_messages")
    with op.batch_alter_table("projects_message_rules", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_projects_message_rules_project_id"))

    op.drop_table("projects_message_rules")
    op.drop_table("projects_message_heard")
    op.drop_table("projects_message_channels")
