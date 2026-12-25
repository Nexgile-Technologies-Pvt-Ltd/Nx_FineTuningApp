"""Tables for privacy rules, screenings, decisions, samples, measurements and runs

Revision: curation_0001
After: nothing
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "curation_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "curation_measurements",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("rules_version", sa.Text(), nullable=False),
        sa.Column("report", sa.JSON(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_curation_measurements")),
    )
    with op.batch_alter_table("curation_measurements", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_measurements_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "curation_privacy_decisions",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("document_version", sa.BigInteger(), nullable=False),
        sa.Column("decision", sa.Text(), nullable=False),
        sa.Column("hold_reasons", sa.JSON(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_curation_privacy_decisions")),
    )
    with op.batch_alter_table("curation_privacy_decisions", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_privacy_decisions_document_id"), ["document_id"], unique=False
        )

    op.create_table(
        "curation_privacy_rules",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("number", sa.BigInteger(), nullable=False),
        sa.Column("version", sa.Text(), nullable=False),
        sa.Column("rules", sa.JSON(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_curation_privacy_rules")),
        sa.UniqueConstraint(
            "project_id", "number", name=op.f("uq_curation_privacy_rules_project_id_number")
        ),
    )
    op.create_table(
        "curation_runs",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("done", sa.BigInteger(), nullable=False),
        sa.Column("total", sa.BigInteger(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("error_next_step", sa.Text(), nullable=True),
        sa.Column("started_at", UtcDateTime(), nullable=False),
        sa.Column("finished_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_curation_runs")),
    )
    with op.batch_alter_table("curation_runs", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_runs_project_id_kind"), ["project_id", "kind"], unique=False
        )

    op.create_table(
        "curation_samples",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("document_version", sa.BigInteger(), nullable=False),
        sa.Column("start", sa.BigInteger(), nullable=False),
        sa.Column("end", sa.BigInteger(), nullable=False),
        sa.Column("language", sa.Text(), nullable=False),
        sa.Column("marks", sa.JSON(), nullable=False),
        sa.Column("finished_at", UtcDateTime(), nullable=True),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("updated_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_curation_samples")),
    )
    with op.batch_alter_table("curation_samples", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_samples_project_id"), ["project_id"], unique=False
        )

    op.create_table(
        "curation_screenings",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("document_version", sa.BigInteger(), nullable=False),
        sa.Column("rules_version", sa.Text(), nullable=False),
        sa.Column("current", sa.Boolean(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("decision", sa.Text(), nullable=True),
        sa.Column("hold_reasons", sa.JSON(), nullable=False),
        sa.Column("findings", sa.JSON(), nullable=False),
        sa.Column("counts", sa.JSON(), nullable=False),
        sa.Column("languages", sa.JSON(), nullable=False),
        sa.Column("unchecked_languages", sa.JSON(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_curation_screenings")),
        sa.UniqueConstraint(
            "document_id",
            "document_version",
            "rules_version",
            name=op.f("uq_curation_screenings_document_id_document_version_rules_version"),
        ),
    )
    with op.batch_alter_table("curation_screenings", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_curation_screenings_project_id_current_status"),
            ["project_id", "current", "status"],
            unique=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("curation_screenings", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_screenings_project_id_current_status"))

    op.drop_table("curation_screenings")
    with op.batch_alter_table("curation_samples", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_samples_project_id"))

    op.drop_table("curation_samples")
    with op.batch_alter_table("curation_runs", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_runs_project_id_kind"))

    op.drop_table("curation_runs")
    op.drop_table("curation_privacy_rules")
    with op.batch_alter_table("curation_privacy_decisions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_privacy_decisions_document_id"))

    op.drop_table("curation_privacy_decisions")
    with op.batch_alter_table("curation_measurements", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_curation_measurements_project_id"))

    op.drop_table("curation_measurements")
