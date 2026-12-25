"""Create the activity log, the list of secrets, the allowed addresses and the connections

Revision: security_0001
After: nothing
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "security_0001"
down_revision = None
branch_labels = None
depends_on = None

# They stop a mistake in the app. Whoever can write the file can also remove them, and then the digests
# in the entries show the change.
_TRIGGERS = {
    "sqlite": tuple(
        f"""
        CREATE TRIGGER security_audit_entries_no_{action.lower()}
        BEFORE {action} ON security_audit_entries
        BEGIN SELECT RAISE(ABORT, 'entries of the activity log cannot be changed'); END
        """
        for action in ("UPDATE", "DELETE")
    ),
    "postgresql": (
        """
        CREATE FUNCTION security_audit_entries_stay() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'entries of the activity log cannot be changed'; END $$
        """,
        """
        CREATE TRIGGER security_audit_entries_stay
        BEFORE UPDATE OR DELETE OR TRUNCATE ON security_audit_entries
        FOR EACH STATEMENT EXECUTE FUNCTION security_audit_entries_stay()
        """,
    ),
}


def upgrade() -> None:
    op.create_table(
        "security_audit_entries",
        sa.Column("number", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("at", UtcDateTime(), nullable=False),
        sa.Column("actor_kind", sa.Text(), nullable=False),
        sa.Column("actor_name", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("object_type", sa.Text(), nullable=False),
        sa.Column("object_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=True),
        sa.Column("result", sa.Text(), nullable=False),
        sa.Column("details", sa.Text(), nullable=False),
        sa.Column("previous_digest", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("number", name=op.f("pk_security_audit_entries")),
        sa.UniqueConstraint("id", name=op.f("uq_security_audit_entries_id")),
    )
    op.create_index(op.f("ix_security_audit_entries_action"), "security_audit_entries", ["action"])
    op.create_index(
        op.f("ix_security_audit_entries_category"), "security_audit_entries", ["category"]
    )
    op.create_index(
        op.f("ix_security_audit_entries_object_type_object_id"),
        "security_audit_entries",
        ["object_type", "object_id"],
    )
    op.create_index(
        op.f("ix_security_audit_entries_project_id"), "security_audit_entries", ["project_id"]
    )

    op.create_table(
        "security_audit_head",
        sa.Column("id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("number", sa.BigInteger(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_security_audit_head")),
    )
    op.create_table(
        "security_connections",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("host", sa.Text(), nullable=False),
        sa.Column("port", sa.BigInteger(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("refusal", sa.Text(), nullable=True),
        sa.Column("via_proxy", sa.Boolean(), nullable=False),
        sa.Column("bytes_sent", sa.BigInteger(), nullable=False),
        sa.Column("bytes_received", sa.BigInteger(), nullable=False),
        sa.Column("started_at", UtcDateTime(), nullable=False),
        sa.Column("ended_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_security_connections")),
    )
    op.create_index(
        op.f("ix_security_connections_host_purpose"), "security_connections", ["host", "purpose"]
    )
    op.create_index(op.f("ix_security_connections_state"), "security_connections", ["state"])

    op.create_table(
        "security_egress_rules",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("host", sa.Text(), nullable=False),
        sa.Column("port", sa.BigInteger(), nullable=False),
        sa.Column("internal", sa.Boolean(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("managed", sa.Boolean(), nullable=False),
        sa.Column("added_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_security_egress_rules")),
        sa.UniqueConstraint(
            "purpose", "host", "port", name=op.f("uq_security_egress_rules_purpose_host_port")
        ),
    )
    op.create_table(
        "security_secrets",
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("screen_path", sa.Text(), nullable=True),
        sa.Column("version", sa.Text(), nullable=True),
        sa.Column("parts", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("name", name=op.f("pk_security_secrets")),
    )
    op.create_table(
        "security_settings",
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("name", name=op.f("pk_security_settings")),
    )
    op.execute(
        sa.text(
            "INSERT INTO security_audit_head (id, number, digest) VALUES (1, 0, :none)"
        ).bindparams(none="0" * 64)
    )
    for statement in _TRIGGERS[op.get_bind().dialect.name]:
        op.execute(statement)


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER security_audit_entries_stay ON security_audit_entries")
        op.execute("DROP FUNCTION security_audit_entries_stay()")
    for table in (
        "settings",
        "secrets",
        "egress_rules",
        "connections",
        "audit_head",
        "audit_entries",
    ):
        op.drop_table(f"security_{table}")
