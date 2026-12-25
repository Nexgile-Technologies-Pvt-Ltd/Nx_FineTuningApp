"""let_somebody_stand_in_and_ask_through_ti

Revision: registry_0009
After: registry_0008
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "registry_0009"
down_revision = "registry_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "registry_stand_ins",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("person_id", sa.Text(), nullable=False),
        sa.Column("person_name", sa.Text(), nullable=False),
        sa.Column("until", UtcDateTime(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("named_by_kind", sa.Text(), nullable=False),
        sa.Column("named_by_name", sa.Text(), nullable=False),
        sa.Column("named_by_id", sa.Text(), nullable=False),
        sa.Column("named_at", UtcDateTime(), nullable=False),
        sa.Column("ended_at", UtcDateTime(), nullable=True),
        sa.Column("ended_by", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_registry_stand_ins")),
    )
    with op.batch_alter_table("registry_stand_ins", schema=None) as batch_op:
        batch_op.create_index(
            "ix_registry_stand_ins_project", ["project_id", "until"], unique=False
        )

    op.create_table(
        "registry_ticket_accounts",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("person_id", sa.Text(), nullable=True),
        sa.Column("person_name", sa.Text(), nullable=True),
        sa.Column("matched_by", sa.Text(), nullable=True),
        sa.Column("seen_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint(
            "project_id", "account_id", name=op.f("pk_registry_ticket_accounts")
        ),
    )
    op.create_table(
        "registry_ticket_tools",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("account", sa.Text(), nullable=False),
        sa.Column("place", sa.Text(), nullable=False),
        sa.Column("ticket_type", sa.Text(), nullable=False),
        sa.Column("approved_status", sa.Text(), nullable=False),
        sa.Column("refused_status", sa.Text(), nullable=False),
        sa.Column("assignment_group", sa.Text(), nullable=False),
        sa.Column("gates", sa.JSON(), nullable=False),
        sa.Column("changed_by", sa.Text(), nullable=False),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.Column("worked_at", UtcDateTime(), nullable=True),
        sa.Column("problem", sa.Text(), nullable=True),
        sa.Column("next_step", sa.Text(), nullable=True),
        sa.Column("failed_since", UtcDateTime(), nullable=True),
        sa.Column("tries", sa.BigInteger(), nullable=False),
        sa.Column("next_try_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("project_id", name=op.f("pk_registry_ticket_tools")),
    )
    op.create_table(
        "registry_tickets",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("gate_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("tool", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("added_at", UtcDateTime(), nullable=False),
        sa.Column("asked_at", UtcDateTime(), nullable=True),
        sa.Column("ticket_id", sa.Text(), nullable=True),
        sa.Column("key", sa.Text(), nullable=True),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=True),
        sa.Column("read_at", UtcDateTime(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["gate_id"],
            ["registry_gates.id"],
            name=op.f("fk_registry_tickets_gate_id_registry_gates"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_registry_tickets")),
    )
    with op.batch_alter_table("registry_tickets", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_registry_tickets_gate_id"), ["gate_id"], unique=False)
        batch_op.create_index("ix_registry_tickets_open", ["project_id", "state"], unique=False)

    with op.batch_alter_table("registry_approvals", schema=None) as batch_op:
        batch_op.add_column(sa.Column("named_by", sa.Text(), server_default="", nullable=False))


def downgrade() -> None:
    with op.batch_alter_table("registry_approvals", schema=None) as batch_op:
        batch_op.drop_column("named_by")

    with op.batch_alter_table("registry_tickets", schema=None) as batch_op:
        batch_op.drop_index("ix_registry_tickets_open")
        batch_op.drop_index(batch_op.f("ix_registry_tickets_gate_id"))

    op.drop_table("registry_tickets")
    op.drop_table("registry_ticket_tools")
    op.drop_table("registry_ticket_accounts")
    with op.batch_alter_table("registry_stand_ins", schema=None) as batch_op:
        batch_op.drop_index("ix_registry_stand_ins_project")

    op.drop_table("registry_stand_ins")
