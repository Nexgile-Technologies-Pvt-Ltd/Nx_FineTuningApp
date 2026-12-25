"""Keeps what conversations are compared by, and lets go of it with them. See ``alike.py``."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from itertools import batched

from sqlalchemy import ColumnElement, and_, delete, select
from sqlalchemy.orm import Session

from nx_engine.contracts.traces import CaseSide
from nx_engine.modules.traces.alike import Mark, are_copies
from nx_engine.modules.traces.models import ConversationRow, SaidRow, TextBandRow, TextRow

SIDES = (CaseSide.TRAINING, CaseSide.TESTING)
MOST_CANDIDATES = 5_000
"""Texts that one text is compared with (proposed). See docs/decisions/E09.2.md."""
_AT_ONCE = 500


def forget_conversations(session: Session, which: ColumnElement[bool]) -> None:
    """Deletes conversations without traces. One with a side stays, without any text: a near
    copy of it can come tomorrow, and has to follow."""
    free = and_(ConversationRow.side.not_in(SIDES), ConversationRow.used_for.is_(None))
    ids = list(session.scalars(select(ConversationRow.id).where(which, free)))
    for some in batched(ids, _AT_ONCE):
        said = [(project_id, key) for project_id, key in session.execute(_said_by(some))]
        session.execute(delete(SaidRow).where(SaidRow.conversation_id.in_(some)))
        session.execute(delete(ConversationRow).where(ConversationRow.id.in_(some)))
        _forget_texts(session, said)


def forget_project(session: Session, project_id: str) -> None:
    for table in (SaidRow, TextBandRow, TextRow, ConversationRow):
        session.execute(delete(table).where(table.project_id == project_id))


def _said_by(conversation_ids: Sequence[str]):  # type: ignore[no-untyped-def]
    return (
        select(SaidRow.project_id, SaidRow.key)
        .where(SaidRow.conversation_id.in_(conversation_ids))
        .distinct()
    )


def _forget_texts(session: Session, said: Iterable[tuple[str, str]]) -> None:
    """The marks of texts that no conversation has any more."""
    by_project: dict[str, list[str]] = {}
    for project_id, key in said:
        by_project.setdefault(project_id, []).append(key)
    for project_id, keys in by_project.items():
        for some in batched(keys, _AT_ONCE):
            still = select(SaidRow.key).where(
                SaidRow.project_id == project_id, SaidRow.key.in_(some)
            )
            gone = set(some) - set(session.scalars(still))
            for table in (TextBandRow, TextRow):
                session.execute(
                    delete(table).where(table.project_id == project_id, table.key.in_(gone))
                )


def remember(session: Session, row: ConversationRow, marks: Sequence[Mark]) -> None:
    """Notes what the conversation says now. What a case with a side said before stays taken."""
    old = set(session.scalars(select(SaidRow.key).where(SaidRow.conversation_id == row.id)))
    new = {it.key: it for it in marks}
    if row.side not in SIDES:
        gone = old - new.keys()
        session.execute(
            delete(SaidRow).where(SaidRow.conversation_id == row.id, SaidRow.key.in_(gone))
        )
        _forget_texts(session, [(row.project_id, key) for key in gone])
    for key in sorted(new.keys() - old):
        it = new[key]
        session.add(SaidRow(conversation_id=row.id, key=key, project_id=row.project_id))
        if session.get(TextRow, (row.project_id, key)) is None:
            session.add(
                TextRow(
                    project_id=row.project_id,
                    key=key,
                    numbers=it.numbers,
                    sketch=it.sketch,
                    words=it.words,
                )
            )
            session.add_all(
                TextBandRow(project_id=row.project_id, band=band, key=key)
                for band in dict.fromkeys(it.bands())
            )
    session.flush()


def copies_of(session: Session, project_id: str, it: Mark) -> list[str]:
    """The keys of the texts that say nearly the same, with its own."""
    candidates = (
        select(TextRow)
        .where(
            TextRow.project_id == project_id,
            TextRow.key.in_(
                select(TextBandRow.key)
                .where(TextBandRow.project_id == project_id, TextBandRow.band.in_(it.bands()))
                .distinct()
            ),
        )
        .limit(MOST_CANDIDATES)
    )
    near = [
        row.key
        for row in session.scalars(candidates)
        if are_copies(it, Mark(row.key, row.numbers, row.sketch, row.words))
    ]
    return list({it.key, *near})


__all__ = ["SIDES", "copies_of", "forget_conversations", "forget_project", "remember"]
