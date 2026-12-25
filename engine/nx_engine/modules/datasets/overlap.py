"""Find rows that are in both the training and the test data (DAT-9).

The check has three steps: the same question, nearly the same question, and the same source
passage. Inside one version it also looks for a document with rows on both sides.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from itertools import groupby, product
from operator import itemgetter
from typing import Any

import numpy as np
from numpy.typing import NDArray
from sqlalchemy import Select, func, select
from sqlalchemy import case as case_when
from sqlalchemy.orm import Session, join

from nx_engine.contracts.datasets import NewRow, OverlapCause, Split, TestCase, VersionState
from nx_engine.modules.datasets import similar
from nx_engine.modules.datasets.codec import questions
from nx_engine.modules.datasets.models import (
    DatasetRecord,
    MemberRecord,
    PassageRow,
    RowPassage,
    RowRecord,
    SketchRecord,
    TestCaseRecord,
    TextKeyRecord,
    VersionRecord,
)

# Reports keep this many overlaps. The count is always complete up to `LIMIT_FOUND`.
KEEP = 10_000
LIMIT_FOUND = 1_000_000
_CHUNK = 50_000
_IN = 500


@dataclass(frozen=True, slots=True)
class Case:
    """A test case as marks, without its text."""

    case_id: str
    test_set_id: str | None
    text_key: bytes
    numbers: bytes
    words: bytes
    sketch: bytes
    chunk_digests: tuple[str, ...]

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.text_key + "\n".join(self.chunk_digests).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Hit:
    """A training row and the test row or test case that it overlaps with."""

    cause: OverlapCause
    similarity: float
    rev: int
    # One of the two is set.
    test_rev: int | None = None
    case: Case | None = None


@dataclass(slots=True)
class Found:
    """Collects hits. A pair counts once, with the first cause that was found."""

    hits: dict[tuple[int, int | str], Hit] = field(default_factory=dict)
    # False when there were too many alike questions to compare all of them.
    complete: bool = True

    @property
    def full(self) -> bool:
        return len(self.hits) >= LIMIT_FOUND

    def add(self, hit: Hit) -> None:
        other: int | str = (
            hit.test_rev
            if hit.test_rev is not None
            else f"{hit.case.test_set_id}\n{hit.case.case_id}"
            if hit.case is not None
            else ""
        )
        if len(self.hits) < LIMIT_FOUND:
            self.hits.setdefault((hit.rev, other), hit)


def marks(cases: Iterable[TestCase], test_set_id: str | None) -> list[Case]:
    wanted = list(cases)
    sketches = similar.sketch([c.question for c in wanted])
    return [
        Case(
            case_id=c.case_id,
            test_set_id=test_set_id,
            text_key=similar.text_key(c.question),
            numbers=similar.numbers_key(c.question),
            words=similar.words_mark(c.question),
            sketch=similar.to_bytes(mark),
            chunk_digests=tuple(sorted(set(c.chunk_digests))),
        )
        for c, mark in zip(wanted, sketches, strict=True)
    ]


def stored_cases(session: Session, line_id: str) -> list[Case]:
    return [
        Case(
            case_id=c.case_id,
            test_set_id=c.test_set_id,
            text_key=c.text_key,
            numbers=c.numbers,
            words=c.words,
            sketch=c.sketch,
            chunk_digests=tuple(json.loads(c.chunk_digests)),
        )
        for c in session.scalars(
            select(TestCaseRecord)
            .where(TestCaseRecord.line_id == line_id)
            .order_by(TestCaseRecord.test_set_id, TestCaseRecord.case_id)
        )
    ]


def training_of_version(version_key: int) -> Select[int]:
    """The rows of one version that a model learns from."""
    m = MemberRecord
    return select(m.rev).where(
        m.version_key == version_key, m.left_out.is_(None), m.split != Split.TEST.value
    )


def training_of_line(line_id: str) -> Select[int]:
    """The training rows of every version of a model line, drafts included."""
    m = MemberRecord
    return (
        select(m.rev)
        .distinct()
        .join(VersionRecord, VersionRecord.key == m.version_key)
        .join(DatasetRecord, DatasetRecord.id == VersionRecord.dataset_id)
        .where(
            DatasetRecord.line_id == line_id,
            VersionRecord.state.in_([VersionState.DRAFT.value, VersionState.FROZEN.value]),
            m.left_out.is_(None),
            m.split != Split.TEST.value,
        )
    )


def _parts[T](items: Sequence[T], size: int = _IN) -> Iterator[Sequence[T]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def marks_of_rows(
    session: Session, rows: Select[int]
) -> Iterator[tuple[NDArray[np.int64], similar.Marks]]:
    """The row numbers and the marks of rows, in batches."""
    wanted = np.fromiter(session.scalars(rows.execution_options(yield_per=10_000)), np.int64)
    wanted.sort()
    for start in range(0, len(wanted), _CHUNK):
        part = wanted[start : start + _CHUNK]
        # Reading a range is much faster than asking for each row. Rows of other versions
        # in between are read and dropped.
        found = session.execute(
            select(SketchRecord.rev, SketchRecord.numbers, SketchRecord.words, SketchRecord.sketch)
            .where(SketchRecord.rev.between(int(part[0]), int(part[-1])))
            .order_by(SketchRecord.rev)
        ).all()
        revs = np.fromiter((f.rev for f in found), np.int64, count=len(found))
        keep = np.flatnonzero(np.isin(revs, part, assume_unique=True)).tolist()
        yield (
            revs[keep],
            similar.Marks.of(
                [found[i].sketch for i in keep],
                [found[i].numbers for i in keep],
                [found[i].words for i in keep],
            ),
        )


def against_cases(session: Session, rows: Select[int], cases: Sequence[Case]) -> Found:
    """Compare training rows with test cases that are not rows of a dataset."""
    found = Found()
    if not cases:
        return found
    by_key: dict[bytes, list[Case]] = {}
    by_passage: dict[str, list[Case]] = {}
    for case in cases:
        by_key.setdefault(case.text_key, []).append(case)
        for digest in case.chunk_digests:
            by_passage.setdefault(digest, []).append(case)
    for keys in _parts(list(by_key)):
        for key, rev in session.execute(
            select(TextKeyRecord.key, TextKeyRecord.rev).where(
                TextKeyRecord.key.in_(keys), TextKeyRecord.rev.in_(rows)
            )
        ):
            for case in by_key[key]:
                found.add(Hit(cause=OverlapCause.SAME_TEXT, similarity=1.0, rev=rev, case=case))

    finder = similar.Finder(
        similar.Marks.of(
            [c.sketch for c in cases], [c.numbers for c in cases], [c.words for c in cases]
        )
    )
    for revs, batch in marks_of_rows(session, rows):
        for own, other, share in finder.near(batch):
            found.add(
                Hit(
                    cause=OverlapCause.NEAR_COPY,
                    similarity=share,
                    rev=int(revs[other]),
                    case=cases[own],
                )
            )
    found.complete = finder.complete

    for digests in _parts(list(by_passage)):
        for digest, rev in session.execute(
            select(PassageRow.chunk_digest, RowPassage.rev)
            .join(RowPassage, RowPassage.passage_key == PassageRow.key)
            .where(PassageRow.chunk_digest.in_(digests), RowPassage.rev.in_(rows))
        ):
            for case in by_passage[digest]:
                found.add(Hit(cause=OverlapCause.SAME_PASSAGE, similarity=1.0, rev=rev, case=case))
    return found


def new_rows_in_cases(rows: Sequence[NewRow], cases: Sequence[Case]) -> dict[int, OverlapCause]:
    """The places of rows that are in no version yet and that overlap with a test case."""
    found: dict[int, OverlapCause] = {}
    if not rows or not cases:
        return found
    keys = {case.text_key for case in cases}
    passages = {digest for case in cases for digest in case.chunk_digests}
    asked = [questions(row.messages) for row in rows]
    whole = ["\n".join(turns) for turns in asked]
    for place, turns in enumerate(asked):
        if any(similar.text_key(text) in keys for text in (*turns, whole[place])):
            found[place] = OverlapCause.SAME_TEXT
    finder = similar.Finder(
        similar.Marks.of(
            [c.sketch for c in cases], [c.numbers for c in cases], [c.words for c in cases]
        )
    )
    for start in range(0, len(whole), _CHUNK):
        texts = whole[start : start + _CHUNK]
        marks = similar.Marks.of(
            [similar.to_bytes(mark) for mark in similar.sketch(texts)],
            [similar.numbers_key(text) for text in texts],
            [similar.words_mark(text) for text in texts],
        )
        for _, other, _ in finder.near(marks):
            found.setdefault(start + other, OverlapCause.NEAR_COPY)
    for place, row in enumerate(rows):
        if any(c.chunk_digest in passages for c in row.citations):
            found.setdefault(place, OverlapCause.SAME_PASSAGE)
    return found


def _on_both_sides(
    session: Session, version_key: int, value: Any, links: Any
) -> Iterator[tuple[int, int]]:
    """Pairs of a training row and a test row that have the same `value`.

    `links` joins the value to the rows of the version. The values are counted first, so the
    work grows with the number of rows and not with the number of pairs.
    """
    m = MemberRecord
    side = case_when((m.split == Split.TEST.value, 1), else_=0)
    here = (m.version_key == version_key, m.left_out.is_(None))
    values = session.scalars(
        select(value)
        .select_from(links)
        .where(*here)
        .group_by(value)
        .having(func.min(side) < func.max(side))
        .order_by(value)
        .limit(LIMIT_FOUND)
    ).all()
    # By its name, because PostgreSQL sorts distinct rows only by what they show.
    tested = side.label("tested")
    for part in _parts(values):
        rows = session.execute(
            select(value, tested, m.rev)
            .select_from(links)
            .where(*here, value.in_(part))
            .distinct()
            .order_by(value, tested, m.rev)
        )
        for _, group in groupby(rows, key=itemgetter(0)):
            sides: tuple[list[int], list[int]] = ([], [])
            for _, is_test, rev in group:
                sides[is_test].append(rev)
            yield from product(*sides)


def inside_version(session: Session, version_key: int) -> Found:
    """Compare the training rows of a version with its own test rows."""
    found = Found()
    m = MemberRecord
    for rev, test_rev in _on_both_sides(
        session,
        version_key,
        TextKeyRecord.key,
        join(m, TextKeyRecord, TextKeyRecord.rev == m.rev),
    ):
        if found.full:
            return found
        found.add(Hit(cause=OverlapCause.SAME_TEXT, similarity=1.0, rev=rev, test_rev=test_rev))

    tests = select(m.rev).where(
        m.version_key == version_key, m.left_out.is_(None), m.split == Split.TEST.value
    )
    for test_revs, tested in marks_of_rows(session, tests):
        finder = similar.Finder(tested)
        for revs, batch in marks_of_rows(session, training_of_version(version_key)):
            for own, other, share in finder.near(batch):
                found.add(
                    Hit(
                        cause=OverlapCause.NEAR_COPY,
                        similarity=share,
                        rev=int(revs[other]),
                        test_rev=int(test_revs[own]),
                    )
                )
        found.complete = found.complete and finder.complete

    passages = join(m, RowPassage, RowPassage.rev == m.rev).join(
        PassageRow, PassageRow.key == RowPassage.passage_key
    )
    for cause, value in (
        (OverlapCause.SAME_PASSAGE, PassageRow.chunk_digest),
        (OverlapCause.SAME_DOCUMENT, PassageRow.document_id),
    ):
        for rev, test_rev in _on_both_sides(session, version_key, value, passages):
            if found.full:
                return found
            found.add(Hit(cause=cause, similarity=1.0, rev=rev, test_rev=test_rev))
    return found


def pair_name(row_digest: str, test_digest: str) -> str:
    """Names a training text and a test text together. It changes when one of them does."""
    return hashlib.sha256(f"{row_digest}\n{test_digest}".encode()).hexdigest()


def digests_of(session: Session, revs: Iterable[int]) -> dict[int, tuple[int, str]]:
    """The row key and the digest of each row."""
    out: dict[int, tuple[int, str]] = {}
    for part in _parts(sorted(set(revs))):
        for rev, row_key, digest in session.execute(
            select(RowRecord.rev, RowRecord.row_key, RowRecord.digest).where(
                RowRecord.rev.in_(part)
            )
        ):
            out[rev] = (row_key, digest)
    return out


def rows_of(version_key: int) -> Select[int]:
    """The rows that go into a version, by row number."""
    m = MemberRecord
    return select(m.rev).where(m.version_key == version_key, m.left_out.is_(None))


def near_pairs(
    session: Session, rows: Select[int], kind: Callable[[int], object | None] = lambda _: ()
) -> Iterator[tuple[int, int]]:
    """Pairs of rows, by row number, that ask the same or nearly the same.

    Used to keep copies on one side of a split, and to find copies. Rows with the same text come
    as a chain, so that 1,000 copies give 999 pairs and not half a million. Each `kind` of rows
    has a chain of its own, and rows for which it is None take no part.
    """
    previous: bytes | None = None
    ends: dict[object, int] = {}
    for key, rev in session.execute(
        select(TextKeyRecord.key, TextKeyRecord.rev)
        .where(TextKeyRecord.rev.in_(rows))
        .order_by(TextKeyRecord.key, TextKeyRecord.rev)
        .execution_options(yield_per=10_000)
    ):
        if key != previous:
            previous, ends = key, {}
        if (own := kind(rev)) is None:
            continue
        if own in ends:
            yield ends[own], rev
        ends[own] = rev

    # Of rows with the same marks only one takes part. The chain above holds the others.
    first: dict[tuple[object, bytes, bytes, bytes], int] = {}
    parts = []
    for revs, batch in marks_of_rows(session, rows):
        new = []
        for index, rev in enumerate(revs.tolist()):
            if (own := kind(rev)) is None:
                continue
            same = (own, batch.sketches[index].tobytes(), batch.numbers[index], batch.words[index])
            if first.setdefault(same, rev) == rev:
                new.append(index)
        parts.append((revs[new], batch.take(new)))
    for place, (own_revs, own_marks) in enumerate(parts):
        finder = similar.Finder(own_marks)
        for other_revs, other_marks in parts[place:]:
            for own, other, _ in finder.near(other_marks):
                one, two = int(own_revs[own]), int(other_revs[other])
                if one < two:
                    yield one, two


def count_cases(session: Session, line_id: str) -> int:
    return (
        session.scalar(
            select(func.count())
            .select_from(TestCaseRecord)
            .where(TestCaseRecord.line_id == line_id)
        )
        or 0
    )
