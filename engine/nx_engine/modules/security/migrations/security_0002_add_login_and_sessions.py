"""Create the tables of the login, and note the ID of a person in the activity log

Revision: security_0002
After: security_0001
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "security_0002"
down_revision = "security_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "security_identity_providers",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("settings", sa.Text(), nullable=False),
        sa.Column("added_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_security_identity_providers")),
    )
    op.create_table(
        "security_people",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("provider_id", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("email", sa.Text(), nullable=True),
        sa.Column("added_at", UtcDateTime(), nullable=False),
        sa.Column("signed_in_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_security_people")),
        sa.UniqueConstraint(
            "provider_id", "subject", name=op.f("uq_security_people_provider_id_subject")
        ),
    )
    op.create_table(
        "security_role_rules",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("provider_id", sa.Text(), nullable=False),
        sa.Column("group_name", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("added_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_security_role_rules")),
        sa.UniqueConstraint(
            "provider_id",
            "group_name",
            "role",
            "project_id",
            name=op.f("uq_security_role_rules_provider_id_group_name_role_project_id"),
        ),
    )
    op.create_table(
        "security_sessions",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("token_digest", sa.Text(), nullable=False),
        sa.Column("person_id", sa.Text(), nullable=False),
        sa.Column("groups", sa.Text(), nullable=False),
        sa.Column("device", sa.Text(), nullable=False),
        sa.Column("started_at", UtcDateTime(), nullable=False),
        sa.Column("used_at", UtcDateTime(), nullable=False),
        sa.Column("ends_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_security_sessions")),
        sa.UniqueConstraint("token_digest", name=op.f("uq_security_sessions_token_digest")),
    )
    op.create_index(op.f("ix_security_sessions_person_id"), "security_sessions", ["person_id"])

    op.create_table(
        "security_sign_ins",
        sa.Column("state_digest", sa.Text(), nullable=False),
        sa.Column("provider_id", sa.Text(), nullable=False),
        sa.Column("browser_digest", sa.Text(), nullable=False),
        sa.Column("asked", sa.Text(), nullable=False),
        sa.Column("challenge", sa.Text(), nullable=False),
        sa.Column("app_state", sa.Text(), nullable=False),
        sa.Column("port", sa.BigInteger(), nullable=True),
        sa.Column("ends_at", UtcDateTime(), nullable=False),
        sa.Column("answered", sa.Boolean(), nullable=False),
        sa.Column("code_digest", sa.Text(), nullable=True),
        sa.Column("person_id", sa.Text(), nullable=True),
        sa.Column("groups", sa.Text(), nullable=True),
        sa.Column("how", sa.Text(), nullable=True),
        sa.Column("session_until", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("state_digest", name=op.f("pk_security_sign_ins")),
        sa.UniqueConstraint("code_digest", name=op.f("uq_security_sign_ins_code_digest")),
    )
    # Not in a batch: that can copy the table, and the triggers that protect it would be gone.
    op.add_column("security_audit_entries", sa.Column("actor_id", sa.Text(), nullable=True))
