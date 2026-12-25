"""Time limits, legal holds and deletion (E20.13)

Revision: security_0005
After: security_0004
"""

import sqlalchemy as sa
from alembic import op
from nx_engine.core.db import UtcDateTime

revision = "security_0005"
down_revision = "security_0004"
branch_labels = None
depends_on = None

# The oldest entries of the activity log may go when their time is over. The note of the first entry that
# stays is written before, in the same transaction, so a mistake elsewhere still deletes nothing.
_ENTRIES = "security_audit_entries"
_FIRST = "(SELECT first_number FROM security_audit_head WHERE id = 1)"
_REFUSE = "'entries of the activity log cannot be changed'"
_NEW = {
    "sqlite": (
        f"DROP TRIGGER {_ENTRIES}_no_delete",
        f"""
        CREATE TRIGGER {_ENTRIES}_no_delete BEFORE DELETE ON {_ENTRIES} WHEN OLD.number >= {_FIRST}
        BEGIN SELECT RAISE(ABORT, {_REFUSE}); END
        """,
    ),
    "postgresql": (
        f"DROP TRIGGER {_ENTRIES}_stay ON {_ENTRIES}",
        f"""
        CREATE FUNCTION {_ENTRIES}_go_in_order() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.number >= {_FIRST} THEN RAISE EXCEPTION {_REFUSE}; END IF;
            RETURN OLD;
        END $$
        """,
        f"""
        CREATE TRIGGER {_ENTRIES}_stay BEFORE UPDATE OR TRUNCATE ON {_ENTRIES}
        FOR EACH STATEMENT EXECUTE FUNCTION {_ENTRIES}_stay()
        """,
        f"""
        CREATE TRIGGER {_ENTRIES}_go_in_order BEFORE DELETE ON {_ENTRIES}
        FOR EACH ROW EXECUTE FUNCTION {_ENTRIES}_go_in_order()
        """,
    ),
}
_OLD = {
    "sqlite": (
        f"DROP TRIGGER {_ENTRIES}_no_delete",
        f"""
        CREATE TRIGGER {_ENTRIES}_no_delete BEFORE DELETE ON {_ENTRIES}
        BEGIN SELECT RAISE(ABORT, {_REFUSE}); END
        """,
    ),
    "postgresql": (
        f"DROP TRIGGER {_ENTRIES}_go_in_order ON {_ENTRIES}",
        f"DROP FUNCTION {_ENTRIES}_go_in_order()",
        f"DROP TRIGGER {_ENTRIES}_stay ON {_ENTRIES}",
        f"""
        CREATE TRIGGER {_ENTRIES}_stay BEFORE UPDATE OR DELETE OR TRUNCATE ON {_ENTRIES}
        FOR EACH STATEMENT EXECUTE FUNCTION {_ENTRIES}_stay()
        """,
    ),
}


def upgrade() -> None:
    op.create_table(
        "security_deletion_questions",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("about", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=True),
        sa.Column("object_id", sa.Text(), nullable=True),
        sa.Column("object_name", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("rules", sa.Text(), nullable=False),
        sa.Column("asked_at", UtcDateTime(), nullable=False),
        sa.Column("choice", sa.Text(), nullable=True),
        sa.Column("why", sa.Text(), nullable=True),
        sa.Column("decided_by", sa.Text(), nullable=True),
        sa.Column("decided_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_security_deletion_questions")),
    )
    with op.batch_alter_table("security_deletion_questions", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_security_deletion_questions_kind_project_id"),
            ["kind", "project_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_security_deletion_questions_object_id"), ["object_id"], unique=False
        )

    op.create_table(
        "security_deletions",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("started_at", UtcDateTime(), nullable=False),
        sa.Column("finished_at", UtcDateTime(), nullable=True),
        sa.Column("items", sa.BigInteger(), nullable=False),
        sa.Column("failed", sa.BigInteger(), nullable=False),
        sa.Column("with_rest", sa.BigInteger(), nullable=False),
        sa.Column("backups", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_security_deletions")),
    )
    with op.batch_alter_table("security_deletions", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_security_deletions_finished_at"), ["finished_at"], unique=False
        )

    op.create_table(
        "security_holds",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("object_id", sa.Text(), nullable=False),
        sa.Column("object_name", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=True),
        sa.Column("why", sa.Text(), nullable=False),
        sa.Column("made_at", UtcDateTime(), nullable=False),
        sa.Column("made_by", sa.Text(), nullable=False),
        sa.Column("ended_at", UtcDateTime(), nullable=True),
        sa.Column("ended_by", sa.Text(), nullable=True),
        sa.Column("ended_why", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_security_holds")),
    )
    op.create_table(
        "security_time_limits",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=True),
        sa.Column("days", sa.BigInteger(), nullable=False),
        sa.Column("is_law", sa.Boolean(), nullable=False),
        sa.Column("why", sa.Text(), nullable=False),
        sa.Column("made_by", sa.Text(), nullable=False),
        sa.Column("from_at", UtcDateTime(), nullable=False),
        sa.Column("until_at", UtcDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_security_time_limits")),
    )
    op.create_table(
        "security_deleted_items",
        sa.Column("deletion_id", sa.Text(), nullable=False),
        sa.Column("position", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("module", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("object_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=True),
        sa.Column("since", UtcDateTime(), nullable=False),
        sa.Column("content_digest", sa.Text(), nullable=True),
        sa.Column("rule", sa.Text(), nullable=False),
        sa.Column("decided", sa.Text(), nullable=True),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("at", UtcDateTime(), nullable=False),
        sa.Column("left", sa.Text(), nullable=False),
        sa.Column("problem", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["deletion_id"],
            ["security_deletions.id"],
            name=op.f("fk_security_deleted_items_deletion_id_security_deletions"),
        ),
        sa.PrimaryKeyConstraint("deletion_id", "position", name=op.f("pk_security_deleted_items")),
    )
    with op.batch_alter_table("security_deleted_items", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_security_deleted_items_object_id"), ["object_id"], unique=False
        )

    with op.batch_alter_table("security_audit_head", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("first_number", sa.BigInteger(), server_default="1", nullable=False)
        )
        batch_op.add_column(
            sa.Column("first_previous", sa.Text(), server_default="0" * 64, nullable=False)
        )

    for statement in _NEW[op.get_bind().dialect.name]:
        op.execute(statement)


def downgrade() -> None:
    for statement in _OLD[op.get_bind().dialect.name]:
        op.execute(statement)
    with op.batch_alter_table("security_audit_head", schema=None) as batch_op:
        batch_op.drop_column("first_previous")
        batch_op.drop_column("first_number")

    with op.batch_alter_table("security_deleted_items", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_security_deleted_items_object_id"))

    op.drop_table("security_deleted_items")
    op.drop_table("security_time_limits")
    op.drop_table("security_holds")
    with op.batch_alter_table("security_deletions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_security_deletions_finished_at"))

    op.drop_table("security_deletions")
    with op.batch_alter_table("security_deletion_questions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_security_deletion_questions_object_id"))
        batch_op.drop_index(batch_op.f("ix_security_deletion_questions_kind_project_id"))

    op.drop_table("security_deletion_questions")
