"""Read and write rows. Everything here takes an open session and never commits."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import astuple
from datetime import datetime
from enum import StrEnum
from itertools import batched
from typing import Any, cast

from sqlalchemy import CursorResult, Row, Select, func, insert, select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.datasets import (
    CheckResult,
    Citation,
    DatasetRow,
    Message,
    Mistake,
    NewRow,
    Preference,
    ReviewState,
    RowKind,
    RowOrigin,
    RowPurpose,
    Split,
    TeacherRecord,
)
from nx_engine.core.ids import new_id
from nx_engine.modules.datasets import similar
from nx_engine.modules.datasets.codec import decode, encode, questions
from nx_engine.modules.datasets.digest import content_digest
from nx_engine.modules.datasets.models import (
    CounterRecord,
    DatasetRecord,
    MemberRecord,
    PassageRow,
    PreferenceRecord,
    RowPassage,
    RowRecord,
    SketchRecord,
    SupportRecord,
    TeacherRow,
    TextKeyRecord,
    VersionRecord,
)

BATCH = 1_000
# A row whose text nobody has looked at yet.
FRESH = {
    "check": CheckResult.NOT_CHECKED.value,
    "support_key": None,
    "review": ReviewState.UNREVIEWED.value,
    "review_key": None,
    "kept": False,
}


def _fingerprint(values: Sequence[object]) -> str:
    text = json.dumps(values, separators=(",", ":"))
    return hashlib.sha256(text.encode("ascii")).hexdigest()


class LeftOutReason(StrEnum):
    """Why a row of a draft does not go into the frozen version."""

    BY_USER = "by_user"
    NOT_SUPPORTED = "not_supported"
    """The check found that no passage supports the answer (DAT-3)."""
    REJECTED = "rejected"
    """A reviewer rejected it (DAT-7)."""
    NOT_BETTER = "not_better"
    """The better answer of a pair is not better than the worse one (DAT-2)."""
    ANSWERED = "answered"
    """A document has the answer to a question that should have none there (DAT-5)."""
    PROMPT_LIMIT = "prompt_limit"
    """The same prompt has enough pairs without this one (DAT-2)."""
    COPY = "copy"
    """Another row asks and answers the same (DAT-6)."""
    CONTRADICTS = "contradicts"
    """A person decided that another answer is the right one (DAT-6)."""
    FOR_TESTING = "for_testing"
    """It asks nearly the same as a conversation of an agent that is for testing (TRC-6)."""


def count_up(session: Session, name: str, by: int = 1) -> int:
    """Add to a counter and return its new value."""
    statement = (
        update(CounterRecord)
        .where(CounterRecord.name == name)
        .values(value=CounterRecord.value + by)
        .returning(CounterRecord.value)
        .execution_options(synchronize_session=False)
    )
    value = session.execute(statement).scalar_one_or_none()
    if value is None:
        session.execute(insert(CounterRecord).values(name=name, value=by))
        return by
    return value


def _keys(
    session: Session,
    table: type[TeacherRow] | type[PassageRow],
    rows: Mapping[str, Mapping[str, Any]],
) -> dict[str, int]:
    """Return the key of each fingerprint, and add the ones that are new."""
    if not rows:
        return {}
    query = select(table.fingerprint, table.key).where(table.fingerprint.in_(list(rows)))
    found = {f: k for f, k in session.execute(query)}
    missing = [{"fingerprint": f, **v} for f, v in rows.items() if f not in found]
    if missing:
        session.execute(insert(table), missing)
        found = {f: k for f, k in session.execute(query)}
    return found


def _teacher_values(teacher: TeacherRecord) -> dict[str, Any]:
    return {name: getattr(teacher, name) for name in TeacherRecord.__slots__}


def _citation_values(citation: Citation) -> dict[str, Any]:
    return {name: getattr(citation, name) for name in Citation.__slots__}


def teacher_key(session: Session, teacher: TeacherRecord) -> int:
    """The key of a stored model record, which is added when it is new."""
    fingerprint = _fingerprint(astuple(teacher))
    return _keys(session, TeacherRow, {fingerprint: _teacher_values(teacher)})[fingerprint]


def write_rows(
    session: Session,
    rows: Sequence[NewRow],
    *,
    now: datetime,
    row_ids: Sequence[str] | None = None,
    row_keys: Sequence[int] | None = None,
    previous: Sequence[int] | None = None,
    import_key: int | None = None,
    written_at: datetime | None = None,
) -> list[tuple[int, int]]:
    """Store the text of rows. Returns `(rev, row_key)` for each. Adds them to no version.

    Pairs also need `write_reasons`, once their version has them.

    `written_at` says when a person wrote them, when that was not just now.
    """
    if not rows:
        return []
    teachers = {_fingerprint(astuple(r.teacher)): r.teacher for r in rows if r.teacher}
    teacher_keys = _keys(session, TeacherRow, {f: _teacher_values(t) for f, t in teachers.items()})

    def key_of(teacher: TeacherRecord | None) -> int | None:
        return None if teacher is None else teacher_keys[_fingerprint(astuple(teacher))]

    citations = {_fingerprint(astuple(c)): c for r in rows for c in r.citations}
    passage_keys: dict[str, int] = {}
    items = [(f, _citation_values(c)) for f, c in citations.items()]
    for start in range(0, len(items), BATCH):
        passage_keys |= _keys(session, PassageRow, dict(items[start : start + BATCH]))

    first = count_up(session, "row", len(rows)) - len(rows) + 1
    out: list[tuple[int, int]] = []
    records = []
    links: list[dict[str, int]] = []
    for index, row in enumerate(rows):
        rev = first + index
        row_key = rev if row_keys is None else row_keys[index]
        out.append((rev, row_key))
        records.append(
            {
                "rev": rev,
                "row_key": row_key,
                "row_id": new_id() if row_ids is None else row_ids[index],
                "digest": content_digest(row),
                "kind": row.kind.value,
                "messages": encode(row.messages),
                "chosen": encode(row.chosen) if row.chosen else None,
                "rejected": encode(row.rejected) if row.rejected else None,
                "tools": row.tools,
                "category": row.category,
                "origin": row.origin.value,
                "purpose": row.purpose.value,
                "synthetic": row.synthetic,
                "teacher_key": key_of(row.teacher),
                "written_by": row.written_by,
                "written_at": None if row.written_by is None else written_at or now,
                "previous_rev": None if previous is None else previous[index],
                "import_key": import_key,
                "created_at": now,
                "trace_id": row.trace_id,
            }
        )
        links.extend(
            {"rev": rev, "ordinal": i, "passage_key": passage_keys[_fingerprint(astuple(c))]}
            for i, c in enumerate(row.citations)
        )
    session.execute(insert(RowRecord), records)
    _write_marks(session, first, rows)
    if links:
        session.execute(insert(RowPassage), links)
    return out


def write_reasons(session: Session, written: Iterable[tuple[int, NewRow]]) -> None:
    """Keep why the better answer of each pair is better. `written` has the `rev` of each row.

    Call it when the rows are in their version. On the team server, a row that is in no version
    belongs to no project yet, and the database refuses what points to it.
    """
    pairs = [(rev, row) for rev, row in written if row.kind is RowKind.PREFERENCE]
    if not pairs:
        return
    models = [row.preference.rejected_teacher for _, row in pairs if row.preference is not None]
    known = {_fingerprint(astuple(t)): t for t in models if t is not None}
    keys = _keys(session, TeacherRow, {f: _teacher_values(t) for f, t in known.items()})
    session.execute(
        insert(PreferenceRecord),
        [
            {
                "rev": rev,
                "prompt_key": prompt_key(row.messages),
                "reason": said.reason,
                "mistake": said.mistake,
                "harmful": said.harmful,
                "rejected_teacher_key": None
                if said.rejected_teacher is None
                else keys[_fingerprint(astuple(said.rejected_teacher))],
            }
            for rev, row in pairs
            for said in (row.preference or Preference(),)
        ],
    )


def prompt_key(messages: Sequence[Message]) -> bytes:
    """The same for each row that asks the same after the same conversation."""
    return similar.text_key("\n".join(f"{m.role} {m.content}" for m in messages))


def _write_marks(session: Session, first: int, rows: Sequence[NewRow]) -> None:
    """Keep what is needed to find copies of these rows later."""
    asked = [questions(row.messages) for row in rows]
    whole = ["\n".join(turns) for turns in asked]
    session.execute(
        insert(SketchRecord),
        [
            {
                "rev": first + index,
                "numbers": similar.numbers_key(text),
                "words": similar.words_mark(text),
                "sketch": similar.to_bytes(mark),
            }
            for index, (text, mark) in enumerate(zip(whole, similar.sketch(whole), strict=True))
        ],
    )
    keys = [
        {"key": key, "rev": first + index}
        for index, turns in enumerate(asked)
        for key in sorted({similar.text_key(t) for t in (*turns, whole[index])})
    ]
    session.execute(insert(TextKeyRecord), keys)


def add_members(
    session: Session,
    version_key: int,
    rows: Sequence[NewRow],
    written: Sequence[tuple[int, int]],
) -> None:
    """Put stored rows at the end of a draft."""
    last = session.scalar(
        select(func.max(MemberRecord.position)).where(MemberRecord.version_key == version_key)
    )
    position = 0 if last is None else last + 1
    session.execute(
        insert(MemberRecord),
        [
            {
                "version_key": version_key,
                "position": position + index,
                "rev": rev,
                "row_key": row_key,
                "split": row.split.value,
                "placed": row.split is not Split.TRAIN,
                "left_out": None,
                **FRESH,
            }
            for index, (row, (rev, row_key)) in enumerate(zip(rows, written, strict=True))
        ],
    )


def lock(session: Session, dataset_id: str) -> None:
    """Let nobody else save what a check of this dataset found until the end of this session.

    With SQLite, only one session writes at a time anyway. With PostgreSQL, a job and the server
    could otherwise save the result of the same check at the same moment. The versions of a
    dataset share their rows, so the lock is for all of them.
    """
    session.execute(
        select(DatasetRecord.id)
        .where(DatasetRecord.id == dataset_id)
        .with_for_update(key_share=True)
    )


def touch(session: Session, version_key: int, changes: int = 1) -> None:
    """Note that a draft changed, so that a freeze or a saved result knows it is old."""
    session.execute(
        update(VersionRecord)
        .where(VersionRecord.key == version_key)
        .values(changes=VersionRecord.changes + changes)
        .execution_options(synchronize_session=False)
    )


def rowcount(result: object) -> int:
    return cast("CursorResult[Any]", result).rowcount


def member_query() -> Select[*tuple[Any, ...]]:
    """Members with the text of their rows, in no order yet."""
    m, r = MemberRecord, RowRecord
    return select(
        m.position,
        m.split,
        m.check,
        m.support_key,
        m.review,
        m.review_key,
        m.left_out,
        r.rev,
        r.row_key,
        r.row_id,
        r.digest,
        r.kind,
        r.messages,
        r.chosen,
        r.rejected,
        r.tools,
        r.category,
        r.origin,
        r.purpose,
        r.synthetic,
        r.teacher_key,
        r.written_by,
        r.written_at,
        r.previous_rev,
        r.import_key,
        r.trace_id,
    ).join(r, r.rev == m.rev)


def teacher(stored: TeacherRow) -> TeacherRecord:
    return TeacherRecord(**{name: getattr(stored, name) for name in TeacherRecord.__slots__})


def teacher_of_key(session: Session, key: int | None) -> TeacherRecord | None:
    return None if key is None else teacher(session.get_one(TeacherRow, key))


def documents(session: Session, revs: Iterable[int]) -> dict[int, tuple[str, ...]]:
    """The IDs of the documents that each of these rows cites."""
    out: dict[int, dict[str, None]] = {}
    for part in batched(revs, BATCH):
        for rev, document_id in session.execute(
            select(RowPassage.rev, PassageRow.document_id)
            .join(PassageRow, PassageRow.key == RowPassage.passage_key)
            .where(RowPassage.rev.in_(part))
            .order_by(RowPassage.rev, RowPassage.ordinal)
        ):
            out.setdefault(rev, {})[document_id] = None
    return {rev: tuple(ids) for rev, ids in out.items()}


def load(session: Session, found: Sequence[Row[Any]]) -> list[DatasetRow]:
    """Turn the result of `member_query` into rows, with their passages and teachers."""
    if not found:
        return []
    citations: dict[int, list[Citation]] = {}
    revs = [f.rev for f in found]
    for start in range(0, len(revs), BATCH):
        passages = session.execute(
            select(RowPassage.rev, PassageRow)
            .join(PassageRow, PassageRow.key == RowPassage.passage_key)
            .where(RowPassage.rev.in_(revs[start : start + BATCH]))
            .order_by(RowPassage.rev, RowPassage.ordinal)
        )
        for rev, passage in passages:
            citations.setdefault(rev, []).append(
                Citation(**{name: getattr(passage, name) for name in Citation.__slots__})
            )
    said = _said(session, [f for f in found if f.kind == RowKind.PREFERENCE])
    keys = {f.teacher_key for f in found} | {p.rejected_teacher_key for p, _ in said.values()}
    keys.discard(None)
    teachers = {
        t.key: teacher(t)
        for t in (
            session.scalars(select(TeacherRow).where(TeacherRow.key.in_(keys))) if keys else ()
        )
    }

    def preference(rev: int) -> Preference:
        if rev not in said:
            return Preference()
        stored, harmful = said[rev]
        key = stored.rejected_teacher_key
        return Preference(
            reason=stored.reason,
            mistake=None if stored.mistake is None else Mistake(stored.mistake),
            harmful=harmful,
            rejected_teacher=None if key is None else teachers[key],
        )

    return [
        DatasetRow(
            row_id=f.row_id,
            position=f.position,
            kind=RowKind(f.kind),
            messages=decode(f.messages),
            chosen=decode(f.chosen),
            rejected=decode(f.rejected),
            tools=f.tools,
            category=f.category,
            split=Split(f.split),
            origin=RowOrigin(f.origin),
            purpose=RowPurpose(f.purpose),
            synthetic=f.synthetic,
            citations=tuple(citations.get(f.rev, ())),
            teacher=None if f.teacher_key is None else teachers[f.teacher_key],
            written_by=f.written_by,
            written_at=f.written_at,
            check=CheckResult(f.check),
            review=ReviewState(f.review),
            content_digest=f.digest,
            preference=preference(f.rev) if f.kind == RowKind.PREFERENCE else None,
            trace_id=f.trace_id,
        )
        for f in found
    ]


def _said(session: Session, found: Sequence[Row[Any]]) -> dict[int, tuple[PreferenceRecord, bool]]:
    """What the preference rows have besides their answers, and whether the worse one is harmful.

    That can come with the row, or from the last check of it.
    """
    out: dict[int, tuple[PreferenceRecord, bool]] = {}
    for part in batched(found, BATCH):
        checks = [f.support_key for f in part if f.support_key is not None]
        marked = set(
            session.scalars(
                select(SupportRecord.rev).where(
                    SupportRecord.key.in_(checks), SupportRecord.harmful
                )
            )
            if checks
            else ()
        )
        for stored in session.scalars(
            select(PreferenceRecord).where(PreferenceRecord.rev.in_([f.rev for f in part]))
        ):
            out[stored.rev] = stored, stored.harmful or stored.rev in marked
    return out


def digests(session: Session, version_key: int) -> Iterator[tuple[str, str]]:
    """The digest and the split of each row that belongs to a version, in order."""
    m, r = MemberRecord, RowRecord
    result = session.execute(
        select(r.digest, m.split)
        .join(r, r.rev == m.rev)
        .where(m.version_key == version_key, m.left_out.is_(None))
        .order_by(m.position)
        .execution_options(yield_per=10_000)
    )
    yield from result
