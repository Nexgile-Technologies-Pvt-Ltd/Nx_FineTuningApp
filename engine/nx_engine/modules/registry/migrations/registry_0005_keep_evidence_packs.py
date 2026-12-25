"""keep_evidence_packs

Revision: registry_0005
After: registry_0004
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "registry_0005"
down_revision = "registry_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "registry_charts",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("chart_id", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("finding", sa.Text(), nullable=False),
        sa.Column("picture_digest", sa.Text(), nullable=False),
        sa.Column("table_csv", sa.Text(), nullable=False),
        sa.Column("attached_by", sa.Text(), nullable=False),
        sa.Column("attached_at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["registry_versions.id"],
            name=op.f("fk_registry_charts_version_id_registry_versions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_registry_charts")),
    )
    with op.batch_alter_table("registry_charts", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_registry_charts_version_id"), ["version_id"], unique=False
        )

    op.create_table(
        "registry_evidence_packs",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("decision_id", sa.Text(), nullable=False),
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("file_name", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("key_id", sa.Text(), nullable=False),
        sa.Column("missing", sa.JSON(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["decision_id"],
            ["registry_decisions.id"],
            name=op.f("fk_registry_evidence_packs_decision_id_registry_decisions"),
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["registry_versions.id"],
            name=op.f("fk_registry_evidence_packs_version_id_registry_versions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_registry_evidence_packs")),
        sa.UniqueConstraint("decision_id", name=op.f("uq_registry_evidence_packs_decision_id")),
    )
    with op.batch_alter_table("registry_evidence_packs", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_registry_evidence_packs_version_id"), ["version_id"], unique=False
        )

    with op.batch_alter_table("registry_decisions", schema=None) as batch_op:
        batch_op.add_column(sa.Column("ended_by", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("registry_decisions", schema=None) as batch_op:
        batch_op.drop_column("ended_by")

    with op.batch_alter_table("registry_evidence_packs", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_registry_evidence_packs_version_id"))

    op.drop_table("registry_evidence_packs")
    with op.batch_alter_table("registry_charts", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_registry_charts_version_id"))

    op.drop_table("registry_charts")
