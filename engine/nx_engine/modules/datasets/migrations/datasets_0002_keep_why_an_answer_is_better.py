"""Keep why the better answer of a pair is better, and mark harmful worse answers.

Revision: datasets_0002
After: datasets_0001
"""

import sqlalchemy as sa
from alembic import op

revision = "datasets_0002"
down_revision = "datasets_0001"
branch_labels = None
depends_on = None

_TABLE = "datasets_preference"
_MESSAGE = "datasets: a stored row never changes"
# Each entry: name, operation, condition.
_RULES = (
    ("datasets_preference_update", "UPDATE", "1 = 1"),
    (
        "datasets_preference_delete",
        "DELETE",
        "EXISTS (SELECT 1 FROM datasets_member WHERE rev = OLD.rev)",
    ),
)


def _protect(dialect: str) -> list[str]:
    """The statements that make the database refuse a change to a stored row."""
    out = []
    for name, operation, condition in _RULES:
        if dialect == "sqlite":
            out.append(
                f"CREATE TRIGGER {name} BEFORE {operation} ON {_TABLE} WHEN {condition} "
                f"BEGIN SELECT RAISE(ABORT, '{_MESSAGE}'); END"
            )
        elif dialect == "postgresql":
            result = "OLD" if operation == "DELETE" else "NEW"
            out += [
                f"CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
                f"IF {condition} THEN RAISE EXCEPTION '{_MESSAGE}'; END IF; "
                f"RETURN {result}; END $$",
                f"CREATE TRIGGER {name} BEFORE {operation} ON {_TABLE} "
                f"FOR EACH ROW EXECUTE FUNCTION {name}()",
            ]
        else:
            raise ValueError(f"No rules for the database {dialect}.")
    return out


def upgrade() -> None:
    op.create_table(
        "datasets_preference",
        sa.Column(
            "rev",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=False,
            nullable=False,
        ),
        sa.Column("prompt_key", sa.LargeBinary(length=16), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("mistake", sa.String(length=16), nullable=True),
        sa.Column("harmful", sa.Boolean(), nullable=False),
        sa.Column(
            "rejected_teacher_key",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            nullable=True,
        ),
        sa.ForeignKeyConstraint(
            ["rejected_teacher_key"],
            ["datasets_teacher.key"],
            name=op.f("fk_datasets_preference_rejected_teacher_key_datasets_teacher"),
        ),
        sa.ForeignKeyConstraint(
            ["rev"], ["datasets_row.rev"], name=op.f("fk_datasets_preference_rev_datasets_row")
        ),
        sa.PrimaryKeyConstraint("rev", name=op.f("pk_datasets_preference")),
    )
    with op.batch_alter_table("datasets_support", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("harmful", sa.Boolean(), server_default=sa.false(), nullable=False)
        )
    for statement in _protect(op.get_bind().dialect.name):
        op.execute(statement)


def downgrade() -> None:
    with op.batch_alter_table("datasets_support", schema=None) as batch_op:
        batch_op.drop_column("harmful")

    op.drop_table("datasets_preference")
    if op.get_bind().dialect.name == "postgresql":
        # The triggers go away with the table, and their functions do not.
        for name, *_ in _RULES:
            op.execute(f"DROP FUNCTION {name}()")
