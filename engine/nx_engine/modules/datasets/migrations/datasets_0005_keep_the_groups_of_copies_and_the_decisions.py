"""Keep the groups of copies, and the decisions about answers that contradict each other.

Revision: datasets_0005
After: datasets_0004
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "datasets_0005"
down_revision = "datasets_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "datasets_compared",
        sa.Column("scope", sa.String(length=36), nullable=False),
        sa.Column("pair", sa.LargeBinary(length=16), nullable=False),
        sa.Column("first", sa.LargeBinary(length=16), nullable=False),
        sa.Column("second", sa.LargeBinary(length=16), nullable=False),
        sa.Column("relation", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("judge", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("compared_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("scope", "pair", name=op.f("pk_datasets_compared")),
        info={"projects": "scope or scope in projects_lines.id"},
    )
    op.create_table(
        "datasets_ruling",
        sa.Column(
            "key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("scope", sa.String(length=36), nullable=False),
        sa.Column("state", sa.String(length=8), nullable=False),
        sa.Column("dismissed", sa.Boolean(), nullable=False),
        sa.Column("sent_back", sa.Boolean(), nullable=False),
        sa.Column("comment", sa.Text(), nullable=False),
        sa.Column("decided_by", sa.Text(), nullable=False),
        sa.Column("decided_at", UtcDateTime(), nullable=False),
        sa.Column("ended", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_datasets_ruling")),
        sa.UniqueConstraint("id", name=op.f("uq_datasets_ruling_id")),
        info={"projects": "scope or scope in projects_lines.id"},
    )
    with op.batch_alter_table("datasets_ruling", schema=None) as batch_op:
        batch_op.create_index("ix_datasets_ruling_scope", ["scope"], unique=False)

    op.create_table(
        "datasets_ruling_answer",
        sa.Column(
            "ruling_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False
        ),
        sa.Column("place", sa.Integer(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("keep", sa.Boolean(), nullable=False),
        sa.Column("condition", sa.Text(), nullable=True),
        sa.Column("context", sa.LargeBinary(length=16), nullable=False),
        sa.Column("answer", sa.LargeBinary(length=16), nullable=False),
        sa.Column("numbers", sa.LargeBinary(length=8), nullable=False),
        sa.Column("words", sa.LargeBinary(), nullable=False),
        sa.Column("sketch", sa.LargeBinary(length=128), nullable=False),
        sa.Column("sources", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["ruling_key"],
            ["datasets_ruling.key"],
            name=op.f("fk_datasets_ruling_answer_ruling_key_datasets_ruling"),
        ),
        sa.PrimaryKeyConstraint("ruling_key", "place", name=op.f("pk_datasets_ruling_answer")),
    )
    op.create_table(
        "datasets_group",
        sa.Column(
            "version_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False
        ),
        sa.Column("name", sa.String(length=16), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=13), nullable=False),
        sa.Column("merged", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_key"],
            ["datasets_version.key"],
            name=op.f("fk_datasets_group_version_key_datasets_version"),
        ),
        sa.PrimaryKeyConstraint("version_key", "name", name=op.f("pk_datasets_group")),
    )
    op.create_table(
        "datasets_group_check",
        sa.Column(
            "version_key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=False,
            nullable=False,
        ),
        sa.Column("changes", sa.Integer(), nullable=False),
        sa.Column("decisions", sa.Integer(), nullable=False),
        sa.Column("rows_checked", sa.Integer(), nullable=False),
        sa.Column("complete", sa.Boolean(), nullable=False),
        sa.Column("checked_at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_key"],
            ["datasets_version.key"],
            name=op.f("fk_datasets_group_check_version_key_datasets_version"),
        ),
        sa.PrimaryKeyConstraint("version_key", name=op.f("pk_datasets_group_check")),
    )
    op.create_table(
        "datasets_ruled",
        sa.Column(
            "version_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False
        ),
        sa.Column(
            "row_key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=False,
            nullable=False,
        ),
        sa.Column(
            "ruling_key", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False
        ),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["ruling_key"],
            ["datasets_ruling.key"],
            name=op.f("fk_datasets_ruled_ruling_key_datasets_ruling"),
        ),
        sa.ForeignKeyConstraint(
            ["version_key"],
            ["datasets_version.key"],
            name=op.f("fk_datasets_ruled_version_key_datasets_version"),
        ),
        sa.PrimaryKeyConstraint("version_key", "row_key", name=op.f("pk_datasets_ruled")),
    )
    with op.batch_alter_table("datasets_ruled", schema=None) as batch_op:
        batch_op.create_index("ix_datasets_ruled_ruling_key", ["ruling_key"], unique=False)

    op.create_table(
        "datasets_group_row",
        sa.Column(
            "version_key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=False,
            nullable=False,
        ),
        sa.Column("name", sa.String(length=16), nullable=False),
        sa.Column(
            "row_key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=False,
            nullable=False,
        ),
        sa.Column("answer", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_key", "name"],
            ["datasets_group.version_key", "datasets_group.name"],
            name=op.f("fk_datasets_group_row_version_key_name_datasets_group"),
        ),
        sa.PrimaryKeyConstraint(
            "version_key", "name", "row_key", name=op.f("pk_datasets_group_row")
        ),
    )
    op.create_table(
        "datasets_answer_mark",
        sa.Column(
            "rev",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=False,
            nullable=False,
        ),
        sa.Column("content", sa.LargeBinary(length=16), nullable=True),
        sa.Column("answer", sa.LargeBinary(length=16), nullable=True),
        sa.Column("context", sa.LargeBinary(length=16), nullable=True),
        sa.ForeignKeyConstraint(
            ["rev"], ["datasets_row.rev"], name=op.f("fk_datasets_answer_mark_rev_datasets_row")
        ),
        sa.PrimaryKeyConstraint("rev", name=op.f("pk_datasets_answer_mark")),
    )


def downgrade() -> None:
    op.drop_table("datasets_answer_mark")
    op.drop_table("datasets_group_row")
    with op.batch_alter_table("datasets_ruled", schema=None) as batch_op:
        batch_op.drop_index("ix_datasets_ruled_ruling_key")

    op.drop_table("datasets_ruled")
    op.drop_table("datasets_group_check")
    op.drop_table("datasets_group")
    op.drop_table("datasets_ruling_answer")
    with op.batch_alter_table("datasets_ruling", schema=None) as batch_op:
        batch_op.drop_index("ix_datasets_ruling_scope")

    op.drop_table("datasets_ruling")
    op.drop_table("datasets_compared")
