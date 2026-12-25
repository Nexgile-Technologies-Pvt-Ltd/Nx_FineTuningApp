"""Service accounts, and the secrets of a team server (E20.8)

Revision: security_0007
After: security_0006
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "security_0007"
down_revision = "security_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "security_server_secrets",
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("box", sa.LargeBinary(), nullable=False),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_security_server_secrets")),
    )
    op.create_table(
        "security_service_accounts",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("what_for", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("ends_at", UtcDateTime(), nullable=False),
        sa.Column("owner_id", sa.Text(), nullable=False),
        sa.Column("without_owner_since", UtcDateTime(), nullable=True),
        sa.Column("made_by", sa.Text(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_security_service_accounts")),
        sa.UniqueConstraint("name", name=op.f("uq_security_service_accounts_name")),
    )
    op.create_table(
        "security_service_keys",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("ending", sa.Text(), nullable=False),
        sa.Column("made_by", sa.Text(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.Column("ends_at", UtcDateTime(), nullable=False),
        sa.Column("taken_back_at", UtcDateTime(), nullable=True),
        sa.Column("used_at", UtcDateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["security_service_accounts.id"],
            name=op.f("fk_security_service_keys_account_id_security_service_accounts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_security_service_keys")),
        sa.UniqueConstraint("digest", name=op.f("uq_security_service_keys_digest")),
    )
    with op.batch_alter_table("security_service_keys", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_security_service_keys_account_id"), ["account_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("security_service_keys", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_security_service_keys_account_id"))
    op.drop_table("security_service_keys")
    op.drop_table("security_service_accounts")
    op.drop_table("security_server_secrets")
