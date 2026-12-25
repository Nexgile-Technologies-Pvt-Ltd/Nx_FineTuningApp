"""What SQLite and PostgreSQL say differently, for the open database (E02.1).

The app keeps its data in SQLite and a team server in PostgreSQL. Most of SQLAlchemy is the same for both. For the rest,
use these functions and `insert`, and never a function of only one of them.
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from . import db
from .db import insert

__all__ = ["epoch", "insert", "items", "larger", "pairs", "start_of_hour"]


def _is_server() -> bool:
    return db.current().engine.dialect.name == "postgresql"


def start_of_hour(moment: Any) -> sa.ColumnElement[Any]:
    """The full hour in UTC before a moment, to group by."""
    if _is_server():
        # As text and not as values, because PostgreSQL takes two values for two different groups.
        parts: tuple[Any, ...] = sa.literal_column("'hour'"), moment, sa.literal_column("'UTC'")
        return sa.func.date_trunc(*parts, type_=db.UtcDateTime())
    form: Any = sa.literal_column("'%Y-%m-%d %H:00:00.000000'")
    return sa.type_coerce(sa.func.strftime(form, moment), db.UtcDateTime())


def epoch(moment: Any) -> sa.ColumnElement[float]:
    """A moment in seconds, to calculate with. The difference of two of them is right, to a millisecond."""
    if _is_server():
        return sa.cast(sa.func.extract("epoch", moment), sa.Double)
    return (sa.func.julianday(moment, type_=sa.Double) - 2_440_587.5) * 86_400


def larger(one: Any, other: Any) -> sa.ColumnElement[Any]:
    """The larger one of two values in the same row. `func.max` with one column looks at all rows."""
    return sa.func.greatest(one, other) if _is_server() else sa.func.max(one, other)


def items(column: Any) -> sa.TableValuedAlias:
    """The texts in a JSON list, one in each row, as the column `value`."""
    if _is_server():
        found = sa.func.json_array_elements_text(sa.cast(column, sa.JSON))
        return found.table_valued("value", name="item").render_derived()
    return sa.func.json_each(column).table_valued("value")


def pairs(column: Any) -> sa.FromClause:
    """The entries of a JSON object with whole numbers, as the columns `key` and `value`."""
    if _is_server():
        texts = sa.func.json_each_text(sa.cast(column, sa.JSON)).table_valued("key", "value")
        number = sa.cast(texts.c.value, sa.BigInteger).label("value")
        return sa.select(texts.c.key, number).select_from(texts).lateral("pair")
    return sa.func.json_each(column).table_valued("key", sa.column("value", sa.BigInteger))
