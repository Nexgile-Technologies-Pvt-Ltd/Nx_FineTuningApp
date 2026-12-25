"""Create the imported token use

Revision: fit_0001
After: nothing
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "fit_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "fit_usage_imports",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("file_name", sa.Text(), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=True),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("engine_run", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("finished_at", UtcDateTime(), nullable=True),
        sa.Column("bytes_read", sa.BigInteger(), nullable=False),
        sa.Column("lines_read", sa.BigInteger(), nullable=False),
        sa.Column("mapping", sa.JSON(), nullable=False),
        sa.Column("report", sa.JSON(), nullable=True),
        sa.Column("problem", sa.Text(), nullable=True),
        sa.Column("next_step", sa.Text(), nullable=True),
        sa.Column("other_import", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fit_usage_imports")),
    )
    op.create_index(
        op.f("ix_fit_usage_imports_project_id"), "fit_usage_imports", ["project_id"], unique=False
    )
    op.create_index(
        "uq_fit_usage_imports_file",
        "fit_usage_imports",
        ["project_id", "sha256"],
        unique=True,
        sqlite_where=sa.text("state = 'done'"),
        postgresql_where=sa.text("state = 'done'"),
    )

    op.create_table(
        "fit_usage_mappings",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("mapping", sa.JSON(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("used_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fit_usage_mappings")),
        sa.UniqueConstraint("name", name=op.f("uq_fit_usage_mappings_name")),
    )
    op.create_table(
        "fit_usage_models",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("item", sa.Text(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("changed_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("project_id", "name", name=op.f("pk_fit_usage_models")),
    )
    op.create_table(
        "fit_usage_rows",
        sa.Column(
            "id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("import_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("task", sa.Text(), nullable=False),
        sa.Column("agent", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("lines", sa.BigInteger(), nullable=False),
        sa.Column("first_line", sa.BigInteger(), nullable=False),
        sa.Column("last_line", sa.BigInteger(), nullable=False),
        sa.Column("requests", sa.BigInteger(), nullable=False),
        sa.Column("lines_without_requests", sa.BigInteger(), nullable=False),
        sa.Column("input_tokens", sa.BigInteger(), nullable=True),
        sa.Column("cached_tokens", sa.BigInteger(), nullable=False),
        sa.Column("cache_write_tokens", sa.BigInteger(), nullable=False),
        sa.Column("output_tokens", sa.BigInteger(), nullable=True),
        sa.Column("output_assumed", sa.Boolean(), nullable=False),
        sa.Column("spend_basis", sa.Text(), nullable=False),
        sa.Column("spend_micros", sa.BigInteger(), nullable=True),
        sa.Column("spend_picos", sa.BigInteger(), nullable=True),
        sa.Column("currency", sa.Text(), nullable=True),
        sa.Column("spend_why", sa.Text(), nullable=False),
        sa.Column("price_id", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["import_id"],
            ["fit_usage_imports.id"],
            name=op.f("fk_fit_usage_rows_import_id_fit_usage_imports"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fit_usage_rows")),
    )
    op.create_index(
        op.f("ix_fit_usage_rows_import_id"), "fit_usage_rows", ["import_id"], unique=False
    )
    op.create_index(
        "ix_fit_usage_rows_project_day", "fit_usage_rows", ["project_id", "day"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_fit_usage_rows_project_day", table_name="fit_usage_rows")
    op.drop_index(op.f("ix_fit_usage_rows_import_id"), table_name="fit_usage_rows")

    op.drop_table("fit_usage_rows")
    op.drop_table("fit_usage_models")
    op.drop_table("fit_usage_mappings")
    op.drop_index("uq_fit_usage_imports_file", table_name="fit_usage_imports")
    op.drop_index(op.f("ix_fit_usage_imports_project_id"), table_name="fit_usage_imports")

    op.drop_table("fit_usage_imports")
