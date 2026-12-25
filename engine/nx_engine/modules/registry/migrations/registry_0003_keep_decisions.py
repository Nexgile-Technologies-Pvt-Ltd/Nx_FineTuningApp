"""keep_decisions

Revision: registry_0003
After: registry_0002
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "registry_0003"
down_revision = "registry_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "registry_gate_settings",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("is_on", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("changed_by_kind", sa.Text(), nullable=False),
        sa.Column("changed_by_name", sa.Text(), nullable=False),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("project_id", "kind", name=op.f("pk_registry_gate_settings")),
    )
    op.create_table(
        "registry_gates",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("subject_key", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("request", sa.JSON(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("opened_by_kind", sa.Text(), nullable=False),
        sa.Column("opened_by_name", sa.Text(), nullable=False),
        sa.Column("opened_at", UtcDateTime(), nullable=False),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_registry_gates")),
    )
    with op.batch_alter_table("registry_gates", schema=None) as batch_op:
        batch_op.create_index("ix_registry_gates_opened", ["opened_at", "id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_registry_gates_project_id"), ["project_id"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_registry_gates_state"), ["state"], unique=False)
        batch_op.create_index(
            "uq_registry_gates_open",
            ["subject_key"],
            unique=True,
            sqlite_where=sa.text("state = 'open'"),
            postgresql_where=sa.text("state = 'open'"),
        )

    op.create_table(
        "registry_decisions",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("gate_id", sa.Text(), nullable=False),
        sa.Column("subject_key", sa.Text(), nullable=False),
        sa.Column("request", sa.JSON(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("is_approved", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("requested_by_kind", sa.Text(), nullable=False),
        sa.Column("requested_by_name", sa.Text(), nullable=False),
        sa.Column("decided_by_kind", sa.Text(), nullable=False),
        sa.Column("decided_by_name", sa.Text(), nullable=False),
        sa.Column("decided_at", UtcDateTime(), nullable=False),
        sa.Column("approver_name", sa.Text(), nullable=True),
        sa.Column("override_ends_at", UtcDateTime(), nullable=True),
        sa.Column("is_automatic", sa.Boolean(), nullable=False),
        sa.Column("ended_at", UtcDateTime(), nullable=True),
        sa.Column("end_reason", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["gate_id"],
            ["registry_gates.id"],
            name=op.f("fk_registry_decisions_gate_id_registry_gates"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_registry_decisions")),
        sa.UniqueConstraint("gate_id", name=op.f("uq_registry_decisions_gate_id")),
    )
    with op.batch_alter_table("registry_decisions", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_registry_decisions_subject_key"), ["subject_key"], unique=False
        )

    op.create_table(
        "registry_decision_subjects",
        sa.Column("decision_id", sa.Text(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["decision_id"],
            ["registry_decisions.id"],
            name=op.f("fk_registry_decision_subjects_decision_id_registry_decisions"),
        ),
        sa.PrimaryKeyConstraint(
            "decision_id", "type", "id", name=op.f("pk_registry_decision_subjects")
        ),
    )
    with op.batch_alter_table("registry_decision_subjects", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_registry_decision_subjects_id"), ["id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("registry_decision_subjects", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_registry_decision_subjects_id"))

    op.drop_table("registry_decision_subjects")
    with op.batch_alter_table("registry_decisions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_registry_decisions_subject_key"))

    op.drop_table("registry_decisions")
    with op.batch_alter_table("registry_gates", schema=None) as batch_op:
        batch_op.drop_index(
            "uq_registry_gates_open",
            sqlite_where=sa.text("state = 'open'"),
            postgresql_where=sa.text("state = 'open'"),
        )
        batch_op.drop_index(batch_op.f("ix_registry_gates_state"))
        batch_op.drop_index(batch_op.f("ix_registry_gates_project_id"))
        batch_op.drop_index("ix_registry_gates_opened")

    op.drop_table("registry_gates")
    op.drop_table("registry_gate_settings")
