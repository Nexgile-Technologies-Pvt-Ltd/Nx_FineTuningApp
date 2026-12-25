"""Create the tables of the catalogue

Revision: catalogue_0001
After: nothing
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "catalogue_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "catalogue_approvals",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("scope_kind", sa.Text(), nullable=False),
        sa.Column("scope_id", sa.Text(), nullable=True),
        sa.Column("document_name", sa.Text(), nullable=False),
        sa.Column("document_digest", sa.Text(), nullable=False),
        sa.Column("document_bytes", sa.BigInteger(), nullable=False),
        sa.Column("approved_by", sa.Text(), nullable=False),
        sa.Column("confirmed_by", sa.Text(), nullable=False),
        sa.Column("starts_on", sa.Date(), nullable=False),
        sa.Column("ends_on", sa.Date(), nullable=False),
        sa.Column("terms_name", sa.Text(), nullable=False),
        sa.Column("terms_version", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("revoked_at", UtcDateTime(), nullable=True),
        sa.Column("revoked_reason", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_catalogue_approvals")),
    )
    with op.batch_alter_table("catalogue_approvals", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_catalogue_approvals_model_id"), ["model_id"], unique=False
        )

    op.create_table(
        "catalogue_confirmations",
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("condition_id", sa.Text(), nullable=False),
        sa.Column("licence_version", sa.Text(), nullable=False),
        sa.Column("confirmed_by", sa.Text(), nullable=False),
        sa.Column("confirmed_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint(
            "model_id", "condition_id", "licence_version", name=op.f("pk_catalogue_confirmations")
        ),
    )
    op.create_table(
        "catalogue_lifted_defaults",
        sa.Column("rule_id", sa.Text(), nullable=False),
        sa.Column("lifted_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("rule_id", name=op.f("pk_catalogue_lifted_defaults")),
    )
    op.create_table(
        "catalogue_permits",
        sa.Column("job_id", sa.Text(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("given_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("job_id", "model_id", "purpose", name=op.f("pk_catalogue_permits")),
    )
    op.create_table(
        "catalogue_rules",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("effect", sa.Text(), nullable=False),
        sa.Column("field", sa.Text(), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("scope_kind", sa.Text(), nullable=False),
        sa.Column("scope_id", sa.Text(), nullable=True),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("created_by", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_catalogue_rules")),
    )
    op.create_table(
        "catalogue_uses",
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=True),
        sa.Column("last_used_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("line_id", "model_id", "purpose", name=op.f("pk_catalogue_uses")),
    )
    with op.batch_alter_table("catalogue_uses", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_catalogue_uses_project_id"), ["project_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("catalogue_uses", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_catalogue_uses_project_id"))

    op.drop_table("catalogue_uses")
    op.drop_table("catalogue_rules")
    op.drop_table("catalogue_permits")
    op.drop_table("catalogue_lifted_defaults")
    op.drop_table("catalogue_confirmations")
    with op.batch_alter_table("catalogue_approvals", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_catalogue_approvals_model_id"))

    op.drop_table("catalogue_approvals")
