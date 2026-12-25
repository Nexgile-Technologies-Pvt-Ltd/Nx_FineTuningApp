"""Create the registry

Revision: registry_0001
After: nothing
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "registry_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "registry_keys",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("public_key", sa.Text(), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("is_own", sa.Boolean(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("decided_at", UtcDateTime(), nullable=True),
        sa.Column("decided_by", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_registry_keys")),
    )
    op.create_table(
        "registry_lines",
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("last_number", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("line_id", name=op.f("pk_registry_lines")),
    )
    with op.batch_alter_table("registry_lines", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_registry_lines_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "registry_versions",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("number", sa.BigInteger(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("content_digest", sa.Text(), nullable=False),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("base_model_id", sa.Text(), nullable=False),
        sa.Column("base_name", sa.Text(), nullable=False),
        sa.Column("base_revision", sa.Text(), nullable=False),
        sa.Column("base_digest", sa.Text(), nullable=False),
        sa.Column("base_licence", sa.Text(), nullable=False),
        sa.Column("method", sa.Text(), nullable=False),
        sa.Column("owner_name", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("traffic_percent", sa.BigInteger(), nullable=False),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("registered_at", UtcDateTime(), nullable=False),
        sa.Column("status_changed_at", UtcDateTime(), nullable=False),
        sa.Column("trained_at", UtcDateTime(), nullable=True),
        sa.Column("parent_version_id", sa.Text(), nullable=True),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("teachers", sa.JSON(), nullable=False),
        sa.Column("precision", sa.Text(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("health", sa.Text(), nullable=False),
        sa.Column("health_reason", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "traffic_percent BETWEEN 0 AND 100", name=op.f("ck_registry_versions_traffic_percent")
        ),
        sa.ForeignKeyConstraint(
            ["line_id"],
            ["registry_lines.line_id"],
            name=op.f("fk_registry_versions_line_id_registry_lines"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_registry_versions")),
        sa.UniqueConstraint("line_id", "number", name=op.f("uq_registry_versions_line_id_number")),
        sa.UniqueConstraint("run_id", name=op.f("uq_registry_versions_run_id")),
    )
    with op.batch_alter_table("registry_versions", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_registry_versions_base_model_id"), ["base_model_id"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_registry_versions_line_id"), ["line_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_registry_versions_parent_version_id"),
            ["parent_version_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_registry_versions_project_id"), ["project_id"], unique=False
        )
        batch_op.create_index(
            "uq_registry_versions_canary",
            ["line_id"],
            unique=True,
            sqlite_where=sa.text("status = 'canary'"),
            postgresql_where=sa.text("status = 'canary'"),
        )
        batch_op.create_index(
            "uq_registry_versions_live",
            ["line_id"],
            unique=True,
            sqlite_where=sa.text("status = 'live'"),
            postgresql_where=sa.text("status = 'live'"),
        )

    op.create_table(
        "registry_files",
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("position", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["registry_versions.id"],
            name=op.f("fk_registry_files_version_id_registry_versions"),
        ),
        sa.PrimaryKeyConstraint("version_id", "position", name=op.f("pk_registry_files")),
    )
    with op.batch_alter_table("registry_files", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_registry_files_digest"), ["digest"], unique=False)

    op.create_table(
        "registry_received_statements",
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("key_id", sa.Text(), nullable=False),
        sa.Column("statement", sa.Text(), nullable=False),
        sa.Column("signature", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["key_id"],
            ["registry_keys.id"],
            name=op.f("fk_registry_received_statements_key_id_registry_keys"),
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["registry_versions.id"],
            name=op.f("fk_registry_received_statements_version_id_registry_versions"),
        ),
        sa.PrimaryKeyConstraint("version_id", name=op.f("pk_registry_received_statements")),
    )
    with op.batch_alter_table("registry_received_statements", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_registry_received_statements_key_id"), ["key_id"], unique=False
        )

    op.create_table(
        "registry_scores",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("evaluation_id", sa.Text(), nullable=False),
        sa.Column("test_set_version_id", sa.Text(), nullable=False),
        sa.Column("against", sa.Text(), nullable=False),
        sa.Column("slice_name", sa.Text(), nullable=True),
        sa.Column("value", sa.Double(), nullable=False),
        sa.Column("low", sa.Double(), nullable=False),
        sa.Column("high", sa.Double(), nullable=False),
        sa.Column("cases", sa.BigInteger(), nullable=False),
        sa.Column("measured_at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["registry_versions.id"],
            name=op.f("fk_registry_scores_version_id_registry_versions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_registry_scores")),
    )
    with op.batch_alter_table("registry_scores", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_registry_scores_evaluation_id"), ["evaluation_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_registry_scores_version_id"), ["version_id"], unique=False
        )

    op.create_table(
        "registry_signatures",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("key_id", sa.Text(), nullable=False),
        sa.Column("source_key_id", sa.Text(), nullable=True),
        sa.Column("signed_by", sa.Text(), nullable=False),
        sa.Column("statement", sa.Text(), nullable=False),
        sa.Column("signature", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("signed_at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["key_id"],
            ["registry_keys.id"],
            name=op.f("fk_registry_signatures_key_id_registry_keys"),
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["registry_versions.id"],
            name=op.f("fk_registry_signatures_version_id_registry_versions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_registry_signatures")),
    )
    with op.batch_alter_table("registry_signatures", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_registry_signatures_version_id"), ["version_id"], unique=False
        )

    op.create_table(
        "registry_status_changes",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("line_id", sa.Text(), nullable=False),
        sa.Column("before", sa.Text(), nullable=False),
        sa.Column("after", sa.Text(), nullable=False),
        sa.Column("traffic_before", sa.BigInteger(), nullable=False),
        sa.Column("traffic_after", sa.BigInteger(), nullable=False),
        sa.Column("actor_kind", sa.Text(), nullable=False),
        sa.Column("actor_name", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("at", UtcDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["registry_versions.id"],
            name=op.f("fk_registry_status_changes_version_id_registry_versions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_registry_status_changes")),
    )
    with op.batch_alter_table("registry_status_changes", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_registry_status_changes_line_id"), ["line_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_registry_status_changes_version_id"), ["version_id"], unique=False
        )

    op.create_table(
        "registry_version_datasets",
        sa.Column("version_id", sa.Text(), nullable=False),
        sa.Column("position", sa.BigInteger(), nullable=False),
        sa.Column("dataset_version_id", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["registry_versions.id"],
            name=op.f("fk_registry_version_datasets_version_id_registry_versions"),
        ),
        sa.PrimaryKeyConstraint(
            "version_id", "position", name=op.f("pk_registry_version_datasets")
        ),
    )
    with op.batch_alter_table("registry_version_datasets", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_registry_version_datasets_dataset_version_id"),
            ["dataset_version_id"],
            unique=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("registry_version_datasets", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_registry_version_datasets_dataset_version_id"))

    op.drop_table("registry_version_datasets")
    with op.batch_alter_table("registry_status_changes", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_registry_status_changes_version_id"))
        batch_op.drop_index(batch_op.f("ix_registry_status_changes_line_id"))

    op.drop_table("registry_status_changes")
    with op.batch_alter_table("registry_signatures", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_registry_signatures_version_id"))

    op.drop_table("registry_signatures")
    with op.batch_alter_table("registry_scores", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_registry_scores_version_id"))
        batch_op.drop_index(batch_op.f("ix_registry_scores_evaluation_id"))

    op.drop_table("registry_scores")
    with op.batch_alter_table("registry_received_statements", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_registry_received_statements_key_id"))

    op.drop_table("registry_received_statements")
    with op.batch_alter_table("registry_files", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_registry_files_digest"))

    op.drop_table("registry_files")
    with op.batch_alter_table("registry_versions", schema=None) as batch_op:
        batch_op.drop_index(
            "uq_registry_versions_live",
            sqlite_where=sa.text("status = 'live'"),
            postgresql_where=sa.text("status = 'live'"),
        )
        batch_op.drop_index(
            "uq_registry_versions_canary",
            sqlite_where=sa.text("status = 'canary'"),
            postgresql_where=sa.text("status = 'canary'"),
        )
        batch_op.drop_index(batch_op.f("ix_registry_versions_project_id"))
        batch_op.drop_index(batch_op.f("ix_registry_versions_parent_version_id"))
        batch_op.drop_index(batch_op.f("ix_registry_versions_line_id"))
        batch_op.drop_index(batch_op.f("ix_registry_versions_base_model_id"))

    op.drop_table("registry_versions")
    with op.batch_alter_table("registry_lines", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_registry_lines_project_id"))

    op.drop_table("registry_lines")
    op.drop_table("registry_keys")
