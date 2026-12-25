"""Find rows that are in both the training and the test data (DAT-9).

The check has three steps: the same question, nearly the same question, and the same source
passage. Inside one version it also looks for a document with rows on both sides.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field

import numpy as np
from numpy.typing import NDArray
from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session, aliased

from nx_engine.contracts.datasets import OverlapCause, Split, TestCase, VersionState
from nx_engine.modules.datasets import similar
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

    @property
    def full(self) -> bool:
        return len(self.hits) >= LIMIT_FOUND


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


@dataclass(frozen=True, slots=True)
class _Marks:
    revs: NDArray[np.int64]
    numbers: list[bytes]
    words: list[bytes]
    sketches: similar.Sketches


def _parts[T](items: Sequence[T], size: int = _IN) -> Iterator[Sequence[T]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _sketch_batches(session: Session, rows: Select[int]) -> Iterator[_Marks]:
    """The sketches of rows in batches, by row number."""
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
        yield _Marks(
            revs=revs[keep],
            numbers=[found[i].numbers for i in keep],
            words=[found[i].words for i in keep],
            sketches=similar.from_bytes([found[i].sketch for i in keep]),
        )


def _same(numbers: bytes, words: bytes, batch: _Marks, index: int) -> bool:
    return numbers == batch.numbers[index] and similar.same_question(words, batch.words[index])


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

    finder = similar.Finder(similar.from_bytes([c.sketch for c in cases]))
    for batch in _sketch_batches(session, rows):
        for own, other, share in finder.near(batch.sketches):
            case = cases[own]
            if _same(case.numbers, case.words, batch, other) and not found.full:
                found.add(
                    Hit(
                        cause=OverlapCause.NEAR_COPY,
                        similarity=share,
                        rev=int(batch.revs[other]),
                        case=case,
                    )
                )

    for digests in _parts(list(by_passage)):
        for digest, rev in session.execute(
            select(PassageRow.chunk_digest, RowPassage.rev)
            .join(RowPassage, RowPassage.passage_key == PassageRow.key)
            .where(PassageRow.chunk_digest.in_(digests), RowPassage.rev.in_(rows))
        ):
            for case in by_passage[digest]:
                found.add(Hit(cause=OverlapCause.SAME_PASSAGE, similarity=1.0, rev=rev, case=case))
    return found


def inside_version(session: Session, version_key: int) -> Found:
    """Compare the training rows of a version with its own test rows."""
    found = Found()
    m = MemberRecord
    tests = select(m.rev).where(
        m.version_key == version_key, m.left_out.is_(None), m.split == Split.TEST.value
    )
    training = training_of_version(version_key)
    ours, theirs = aliased(TextKeyRecord), aliased(TextKeyRecord)
    same_text = (
        select(ours.rev, theirs.rev)
        .distinct()
        .join(theirs, theirs.key == ours.key)
        .where(theirs.rev.in_(tests), ours.rev.in_(training))
        .limit(LIMIT_FOUND)
    )
    for rev, test_rev in session.execute(same_text):
        found.add(Hit(cause=OverlapCause.SAME_TEXT, similarity=1.0, rev=rev, test_rev=test_rev))

    for tested in _sketch_batches(session, tests):
        finder = similar.Finder(tested.sketches)
        for batch in _sketch_batches(session, training):
            for own, other, share in finder.near(batch.sketches):
                if _same(tested.numbers[own], tested.words[own], batch, other) and not found.full:
                    found.add(
                        Hit(
                            cause=OverlapCause.NEAR_COPY,
                            similarity=share,
                            rev=int(batch.revs[other]),
                            test_rev=int(tested.revs[own]),
                        )
                    )

    passage, test_passage = aliased(PassageRow), aliased(PassageRow)
    link, test_link = aliased(RowPassage), aliased(RowPassage)
    for cause, column in (
        (OverlapCause.SAME_PASSAGE, "chunk_digest"),
        (OverlapCause.SAME_DOCUMENT, "document_id"),
    ):
        shared = (
            select(link.rev, test_link.rev)
            .distinct()
            .join(passage, passage.key == link.passage_key)
            .join(test_passage, getattr(test_passage, column) == getattr(passage, column))
            .join(test_link, test_link.passage_key == test_passage.key)
            .where(test_link.rev.in_(tests), link.rev.in_(training))
            .limit(LIMIT_FOUND)
        )
        for rev, test_rev in session.execute(shared):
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


def near_pairs(session: Session, version_key: int) -> Iterator[tuple[int, int]]:
    """Pairs of rows of a version, by row number, that ask the same or nearly the same.

    Used to keep copies on one side of a split. Rows with the same text come as a chain, so
    that 1,000 copies give 999 pairs and not half a million.
    """
    m = MemberRecord
    rows = select(m.rev).where(m.version_key == version_key, m.left_out.is_(None))
    previous: tuple[bytes, int] | None = None
    for key, rev in session.execute(
        select(TextKeyRecord.key, TextKeyRecord.rev)
        .where(TextKeyRecord.rev.in_(rows))
        .order_by(TextKeyRecord.key, TextKeyRecord.rev)
        .execution_options(yield_per=10_000)
    ):
        if previous is not None and previous[0] == key:
            yield previous[1], rev
        previous = (key, rev)

    # Of rows with the same marks only one takes part. The chain above holds the others.
    first: dict[tuple[bytes, bytes, bytes], int] = {}
    parts = []
    for batch in _sketch_batches(session, rows):
        new = []
        for index, rev in enumerate(batch.revs.tolist()):
            same = (batch.sketches[index].tobytes(), batch.numbers[index], batch.words[index])
            if first.setdefault(same, rev) == rev:
                new.append(index)
        parts.append(
            _Marks(
                revs=batch.revs[new],
                numbers=[batch.numbers[i] for i in new],
                words=[batch.words[i] for i in new],
                sketches=batch.sketches[new],
            )
        )
    for place, left in enumerate(parts):
        finder = similar.Finder(left.sketches)
        for right in parts[place:]:
            for own, other, _ in finder.near(right.sketches):
                if _same(left.numbers[own], left.words[own], right, other):
                    one, two = int(left.revs[own]), int(right.revs[other])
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
