"""Compare two versions: which rows were added, removed or changed.

Rows are matched in two steps. First by their ID, which stays the same when a draft starts
from an earlier version. Rows that are left are matched by their content, so that a file
that was imported twice does not look completely new. Both steps run in the database, and
the result is streamed, so the size of a version does not matter for the memory.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from sqlalchemy import Select, and_, func, literal, not_, or_, select, union_all
from sqlalchemy.orm import Session, aliased

from nx_engine.modules.datasets.models import MemberRecord, RowRecord


class Change(StrEnum):
    ADDED = "added"
    REMOVED = "removed"
    CHANGED = "changed"


@dataclass(slots=True)
class Counts:
    added: int = 0
    removed: int = 0
    changed: int = 0


def _side(version_key: int, other_key: int, name: str) -> Any:
    """The rows of one version that the other version does not have by ID.

    `place` numbers rows with the same content, so that two copies on one side match two
    copies on the other side, and not one.
    """
    m, other, r = MemberRecord, aliased(MemberRecord), RowRecord
    return (
        select(
            m.position.label("position"),
            m.split.label("split"),
            r.digest.label("digest"),
            func.row_number()
            .over(partition_by=r.digest, order_by=(m.split, m.position))
            .label("place"),
        )
        .join(r, r.rev == m.rev)
        .outerjoin(
            other,
            and_(
                other.version_key == other_key,
                other.row_key == m.row_key,
                other.left_out.is_(None),
            ),
        )
        .where(m.version_key == version_key, m.left_out.is_(None), other.version_key.is_(None))
        .cte(name)
    )


def changed_by_id(old_key: int, new_key: int) -> Select[*tuple[Any, ...]]:
    old, new = aliased(MemberRecord), aliased(MemberRecord)
    old_row, new_row = aliased(RowRecord), aliased(RowRecord)
    return (
        select(
            literal(Change.CHANGED.value).label("change"),
            old.position.label("old_position"),
            new.position.label("new_position"),
        )
        .join(new, and_(new.version_key == new_key, new.row_key == old.row_key))
        .join(old_row, old_row.rev == old.rev)
        .join(new_row, new_row.rev == new.rev)
        .where(
            old.version_key == old_key,
            old.left_out.is_(None),
            new.left_out.is_(None),
            # Most rows are the very same text and place, which needs no look at the rows.
            not_(and_(old.rev == new.rev, old.split == new.split)),
            or_(old_row.digest != new_row.digest, old.split != new.split),
        )
    )


def left_over(old_key: int, new_key: int) -> Any:
    old, new = _side(old_key, new_key, "old_side"), _side(new_key, old_key, "new_side")
    same = and_(old.c.digest == new.c.digest, old.c.place == new.c.place)
    return union_all(
        select(
            literal(Change.REMOVED.value).label("change"),
            old.c.position.label("old_position"),
            literal(None).label("new_position"),
        )
        .outerjoin(new, same)
        .where(new.c.digest.is_(None)),
        select(
            literal(Change.ADDED.value),
            literal(None),
            new.c.position,
        )
        .outerjoin(old, same)
        .where(old.c.digest.is_(None)),
        # The same text on another side of the split.
        select(literal(Change.CHANGED.value), old.c.position, new.c.position)
        .join(new, same)
        .where(old.c.split != new.c.split),
    )


def differences(
    session: Session, old_key: int, new_key: int
) -> Iterator[tuple[Change, int | None, int | None]]:
    """Yield `(change, old position, new position)` for every row that differs."""
    for query in (changed_by_id(old_key, new_key), left_over(old_key, new_key)):
        result = session.execute(query.execution_options(yield_per=10_000))
        for change, old_position, new_position in result:
            yield Change(change), old_position, new_position


class Stopwatch:
    def __init__(self) -> None:
        self._start = time.monotonic()

    @property
    def milliseconds(self) -> int:
        return round((time.monotonic() - self._start) * 1000)
