"""Keep what a version should consist of, and where the answer to a question was looked for.

Revision: datasets_0004
After: datasets_0003
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "datasets_0004"
down_revision = "datasets_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "datasets_mix",
        sa.Column(
            "key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("scope", sa.String(length=36), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("settings", sa.Text(), nullable=False),
        sa.Column("created_by", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_datasets_mix")),
        sa.UniqueConstraint("scope", "version", name=op.f("uq_datasets_mix_scope_version")),
    )
    op.create_table(
        "datasets_made_up_in_test",
        sa.Column(
            "version_key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=False,
            nullable=False,
        ),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("decided_by", sa.Text(), nullable=False),
        sa.Column("decided_at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_key"],
            ["datasets_version.key"],
            name=op.f("fk_datasets_made_up_in_test_version_key_datasets_version"),
        ),
        sa.PrimaryKeyConstraint("version_key", name=op.f("pk_datasets_made_up_in_test")),
    )
    op.create_table(
        "datasets_search",
        sa.Column(
            "rev",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=False,
            nullable=False,
        ),
        sa.Column("words", sa.Text(), nullable=False),
        sa.Column("digest", sa.String(length=64), nullable=True),
        sa.Column("passages", sa.Integer(), nullable=False),
        sa.Column("documents", sa.Integer(), nullable=False),
        sa.Column("closest", sa.Text(), nullable=False),
        sa.Column("searched_at", UtcDateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["rev"], ["datasets_row.rev"], name=op.f("fk_datasets_search_rev_datasets_row")
        ),
        sa.PrimaryKeyConstraint("rev", name=op.f("pk_datasets_search")),
    )


def downgrade() -> None:
    op.drop_table("datasets_search")
    op.drop_table("datasets_made_up_in_test")
    op.drop_table("datasets_mix")
