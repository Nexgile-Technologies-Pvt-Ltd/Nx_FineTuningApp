"""keep_cards

Revision: registry_0006
After: registry_0005
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "registry_0006"
down_revision = "registry_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "registry_card_templates",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("file_name", sa.Text(), nullable=False),
        sa.Column("format", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("matches", sa.JSON(), nullable=False),
        sa.Column("changed_by", sa.Text(), nullable=False),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_registry_card_templates")),
    )
    with op.batch_alter_table("registry_card_templates", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_registry_card_templates_kind"), ["kind"], unique=False)

    op.create_table(
        "registry_card_texts",
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("subject_id", sa.Text(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=True),
        sa.Column("limits", sa.Text(), nullable=True),
        sa.Column("owner", sa.Text(), nullable=True),
        sa.Column("risk_class", sa.Text(), nullable=True),
        sa.Column("changed_by", sa.Text(), nullable=False),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("kind", "subject_id", name=op.f("pk_registry_card_texts")),
    )
    op.create_table(
        "registry_card_copies",
        sa.Column("decision_id", sa.Text(), nullable=False),
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("content", sa.JSON(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["decision_id"],
            ["registry_decisions.id"],
            name=op.f("fk_registry_card_copies_decision_id_registry_decisions"),
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["registry_versions.id"],
            name=op.f("fk_registry_card_copies_version_id_registry_versions"),
        ),
        sa.PrimaryKeyConstraint("decision_id", name=op.f("pk_registry_card_copies")),
    )
    with op.batch_alter_table("registry_card_copies", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_registry_card_copies_version_id"), ["version_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("registry_card_copies", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_registry_card_copies_version_id"))

    op.drop_table("registry_card_copies")
    op.drop_table("registry_card_texts")
    with op.batch_alter_table("registry_card_templates", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_registry_card_templates_kind"))

    op.drop_table("registry_card_templates")
