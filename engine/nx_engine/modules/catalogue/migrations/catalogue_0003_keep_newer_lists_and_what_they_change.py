"""Keep newer lists, what they change, and what was decided about it

Revision: catalogue_0003
After: catalogue_0002
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "catalogue_0003"
down_revision = "catalogue_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "catalogue_change_items",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("change_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("subject_id", sa.Text(), nullable=False),
        sa.Column("subject_name", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=True),
        sa.Column("project_id", sa.Text(), nullable=True),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("terms_version", sa.Text(), nullable=True),
        sa.Column("before_code", sa.Text(), nullable=True),
        sa.Column("after_code", sa.Text(), nullable=True),
        sa.Column("last_used_at", UtcDateTime(), nullable=True),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("decided_by", sa.Text(), nullable=True),
        sa.Column("decided_at", UtcDateTime(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("replacement_id", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_catalogue_change_items")),
    )
    with op.batch_alter_table("catalogue_change_items", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_catalogue_change_items_change_id"), ["change_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_catalogue_change_items_line_id"), ["line_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_catalogue_change_items_project_id"), ["project_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_catalogue_change_items_state"), ["state"], unique=False
        )

    op.create_table(
        "catalogue_changes",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("list_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("model_ids", sa.Text(), nullable=False),
        sa.Column("before", sa.Text(), nullable=False),
        sa.Column("after", sa.Text(), nullable=False),
        sa.Column("direction", sa.Text(), nullable=False),
        sa.Column("is_warning", sa.Boolean(), nullable=False),
        sa.Column("takes_back", sa.Text(), nullable=True),
        sa.Column("found_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_catalogue_changes")),
        info={"projects": "shared: about base models, which everybody may see"},
    )
    with op.batch_alter_table("catalogue_changes", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_catalogue_changes_list_id"), ["list_id"], unique=False)

    op.create_table(
        "catalogue_lists",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("released_on", sa.Date(), nullable=False),
        sa.Column("edition", sa.BigInteger(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("key_id", sa.Text(), nullable=True),
        sa.Column("models", sa.Text(), nullable=False),
        sa.Column("taken_at", UtcDateTime(), nullable=False),
        sa.Column("taken_by", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_catalogue_lists")),
        info={"projects": "shared: about base models, which everybody may see"},
    )
    op.create_table(
        "catalogue_update_address",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("looked_at", UtcDateTime(), nullable=True),
        sa.Column("problem", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_catalogue_update_address")),
        info={"projects": "shared: about base models, which everybody may see"},
    )


def downgrade() -> None:
    op.drop_table("catalogue_update_address")
    op.drop_table("catalogue_lists")
    with op.batch_alter_table("catalogue_changes", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_catalogue_changes_list_id"))

    op.drop_table("catalogue_changes")
    with op.batch_alter_table("catalogue_change_items", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_catalogue_change_items_state"))
        batch_op.drop_index(batch_op.f("ix_catalogue_change_items_project_id"))
        batch_op.drop_index(batch_op.f("ix_catalogue_change_items_line_id"))
        batch_op.drop_index(batch_op.f("ix_catalogue_change_items_change_id"))

    op.drop_table("catalogue_change_items")
