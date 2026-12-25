"""Keeps what conversations are compared by, and lets go of it with them. See ``alike.py``."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import asdict
from itertools import batched

from sqlalchemy import ColumnElement, and_, delete, func, insert, select
from sqlalchemy.orm import Session

from nx_engine.contracts.traces import CaseSide
from nx_engine.modules.traces.alike import Mark, copies_among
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
    added = sorted(new.keys() - old)
    if not added:
        return
    mine = {"project_id": row.project_id}
    session.execute(
        insert(SaidRow), [{**mine, "conversation_id": row.id, "key": key} for key in added]
    )
    known = select(TextRow.key).where(TextRow.project_id == row.project_id, TextRow.key.in_(added))
    unknown = sorted(set(added) - set(session.scalars(known)))
    if unknown:
        session.execute(insert(TextRow), [{**mine, **asdict(new[key])} for key in unknown])
        session.execute(
            insert(TextBandRow),
            [
                {**mine, "band": band, "key": key}
                for key in unknown
                for band in dict.fromkeys(new[key].bands())
            ],
        )


def groups_like(
    session: Session, project_id: str, marks: Iterable[Mark], *, but_not: str = ""
) -> dict[str, CaseSide]:
    """The groups with a conversation that is a copy of one of these, and their sides.

    A conversation that is kept out counts only for what it was used for before. All others that
    say the same text are in one group, together with those that say nearly the same, because
    each one was compared when it came. So one of them is enough. Only a text that is new needs a
    search for near copies.
    """
    found: dict[str, CaseSide] = {}
    for it in marks:
        same = _groups_with(session, project_id, [it.key], but_not)
        found |= same or _groups_with(session, project_id, _near(session, project_id, it), but_not)
    return found


def _groups_with(
    session: Session, project_id: str, keys: Sequence[str], but_not: str
) -> dict[str, CaseSide]:
    """Looks at one conversation for each of these texts."""
    side = func.coalesce(ConversationRow.used_for, ConversationRow.side)
    one = (
        select(SaidRow.conversation_id)
        .join(ConversationRow, ConversationRow.id == SaidRow.conversation_id)
        .where(
            SaidRow.project_id == project_id,
            SaidRow.key == TextRow.key,
            SaidRow.conversation_id != but_not,
            side != CaseSide.KEPT_OUT,
        )
        .limit(1)
        .correlate(TextRow)
        .scalar_subquery()
    )
    found: dict[str, CaseSide] = {}
    for some in batched(keys, _AT_ONCE):
        ids = select(one).where(TextRow.project_id == project_id, TextRow.key.in_(some))
        speakers = sorted({id_ for id_ in session.scalars(ids) if id_ is not None})
        rows = session.execute(
            select(ConversationRow.group_id, side).where(ConversationRow.id.in_(speakers))
        )
        found |= {group_id: CaseSide(its_side) for group_id, its_side in rows}
    return found


def _near(session: Session, project_id: str, it: Mark) -> list[str]:
    """The keys of the texts that say nearly the same."""
    in_common = select(TextBandRow.key).where(
        TextBandRow.project_id == project_id, TextBandRow.band.in_(it.bands())
    )
    candidates = (
        select(TextRow.key, TextRow.numbers, TextRow.sketch, TextRow.words)
        .where(
            TextRow.project_id == project_id,
            TextRow.key.in_(in_common),
            TextRow.numbers == it.numbers,
        )
        .limit(MOST_CANDIDATES)
    )
    return copies_among(it, [Mark(*row) for row in session.execute(candidates)])


__all__ = ["SIDES", "forget_conversations", "forget_project", "groups_like", "remember"]
