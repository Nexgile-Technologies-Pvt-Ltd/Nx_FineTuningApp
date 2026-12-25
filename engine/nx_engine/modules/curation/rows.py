"""What SQLite and PostgreSQL can both do, but each with a name of its own."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import DeclarativeBase, InstrumentedAttribute, Session


def insert(session: Session, table: type[DeclarativeBase]) -> sqlite.Insert | postgresql.Insert:
    """An insert that can say what happens when the row is there already (`on_conflict_…`)."""
    return postgresql.insert(table) if _is_postgres(session) else sqlite.insert(table)


def numbers_in[T](session: Session, column: InstrumentedAttribute[T]) -> sa.TableValuedAlias:
    """The parts of a JSON object with numbers, as rows with `key` and `value`."""
    each = sa.func.json_each_text if _is_postgres(session) else sa.func.json_each
    return each(column).table_valued("key", "value")


def texts_in[T](session: Session, column: InstrumentedAttribute[T]) -> sa.TableValuedAlias:
    """The parts of a JSON list with texts, as rows with `value`."""
    each = sa.func.json_array_elements_text if _is_postgres(session) else sa.func.json_each
    return each(column).table_valued("value")


def _is_postgres(session: Session) -> bool:
    return session.get_bind().dialect.name == "postgresql"
