"""name_each_person_by_their_id_and_keep_ap

Revision: registry_0008
After: registry_0007
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "registry_0008"
down_revision = "registry_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "registry_approvals",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("gate_id", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("by_kind", sa.Text(), nullable=False),
        sa.Column("by_name", sa.Text(), nullable=False),
        sa.Column("by_id", sa.Text(), nullable=False),
        sa.Column("at", UtcDateTime(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("approver_name", sa.Text(), nullable=True),
        sa.Column("override_ends_at", UtcDateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["gate_id"],
            ["registry_gates.id"],
            name=op.f("fk_registry_approvals_gate_id_registry_gates"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_registry_approvals")),
    )
    with op.batch_alter_table("registry_approvals", schema=None) as batch_op:
        batch_op.create_index("ix_registry_approvals_gate", ["gate_id", "at"], unique=False)

    with op.batch_alter_table("registry_decisions", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("requested_by_id", sa.Text(), server_default="", nullable=False)
        )
        batch_op.add_column(
            sa.Column("decided_by_id", sa.Text(), server_default="", nullable=False)
        )
        batch_op.add_column(sa.Column("made_by", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("approvals", sa.JSON(), nullable=True))

    with op.batch_alter_table("registry_gate_settings", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("approvals_needed", sa.BigInteger(), server_default="1", nullable=False)
        )
        batch_op.add_column(
            sa.Column("changed_by_id", sa.Text(), server_default="", nullable=False)
        )

    with op.batch_alter_table("registry_gates", schema=None) as batch_op:
        batch_op.add_column(sa.Column("opened_by_id", sa.Text(), server_default="", nullable=False))

    with op.batch_alter_table("registry_status_changes", schema=None) as batch_op:
        batch_op.add_column(sa.Column("actor_id", sa.Text(), server_default="", nullable=False))

    with op.batch_alter_table("registry_versions", schema=None) as batch_op:
        batch_op.add_column(sa.Column("held_by_id", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("registry_versions", schema=None) as batch_op:
        batch_op.drop_column("held_by_id")

    with op.batch_alter_table("registry_status_changes", schema=None) as batch_op:
        batch_op.drop_column("actor_id")

    with op.batch_alter_table("registry_gates", schema=None) as batch_op:
        batch_op.drop_column("opened_by_id")

    with op.batch_alter_table("registry_gate_settings", schema=None) as batch_op:
        batch_op.drop_column("changed_by_id")
        batch_op.drop_column("approvals_needed")

    with op.batch_alter_table("registry_decisions", schema=None) as batch_op:
        batch_op.drop_column("approvals")
        batch_op.drop_column("made_by")
        batch_op.drop_column("decided_by_id")
        batch_op.drop_column("requested_by_id")

    with op.batch_alter_table("registry_approvals", schema=None) as batch_op:
        batch_op.drop_index("ix_registry_approvals_gate")

    op.drop_table("registry_approvals")
