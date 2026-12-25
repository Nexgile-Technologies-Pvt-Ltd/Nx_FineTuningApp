"""Merge copies, and let a person decide between answers that contradict each other (DAT-6).

`alike.py` says which rows belong together. This module keeps the result of the last check for each
version, and what people decided.

A decision is about answers, not about single rows. It names each answer, the question and the
documents by marks. So it also holds for a row that comes later: one with the same answer, or one
that a model writes from the same version of the same document. It ends when somebody takes it
back, and when one of its documents gets a new version.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from functools import partial
from itertools import batched, cycle
from typing import TYPE_CHECKING, Any

from pydantic import Field, field_validator
from sqlalchemy import Select, delete, func, insert, select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.datasets import (
    CheckResult,
    DatasetRow,
    DatasetsError,
    ReviewState,
    RowKind,
    RowOrigin,
    RowPurpose,
    VersionState,
)
from nx_engine.contracts.sources import Document, DocumentNotFoundError, TextNotAvailableError
from nx_engine.core.ids import new_id
from nx_engine.core.types import ContractModel
from nx_engine.modules.datasets import alike, overlap, similar, store
from nx_engine.modules.datasets.alike import Member, Relation
from nx_engine.modules.datasets.answers import text_of
from nx_engine.modules.datasets.models import (
    AnswerMarkRecord,
    ComparedRecord,
    CounterRecord,
    DatasetRecord,
    GroupCheckRecord,
    GroupRecord,
    GroupRowRecord,
    MemberRecord,
    PassageRow,
    RowPassage,
    RowRecord,
    RuledRecord,
    RulingAnswerRecord,
    RulingRecord,
    SketchRecord,
    VersionRecord,
)
from nx_engine.modules.datasets.review import scope_of
from nx_engine.modules.datasets.sources_of import documents_of
from nx_engine.modules.datasets.store import LeftOutReason

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService

COPY, CONTRADICTS = LeftOutReason.COPY, LeftOutReason.CONTRADICTS
# A decision keeps the marks of so many rows of each answer.
_MARKED = 50
# A note is about so many contradictions at most.
_NOTED = 1000


class GroupKind(StrEnum):
    COPIES = "copies"
    CONTRADICTION = "contradiction"
    UNCLEAR = "unclear"
    """The answers differ, and neither a judge nor a person has compared them."""


CONFLICTS = (GroupKind.CONTRADICTION.value, GroupKind.UNCLEAR.value)


class RulingState(StrEnum):
    ACTIVE = "active"
    UNDONE = "undone"
    REPLACED = "replaced"
    OUTDATED = "outdated"
    """A document has a new version since the decision."""


class GroupGoneError(DatasetsError):
    code = "datasets.group_gone"
    status = 409


# So much of a comment goes along with a document that is sent back.
LONGEST_REASON = 300


class DecisionNotPossibleError(DatasetsError):
    code = "datasets.decision_not_possible"


class AnswerChoice(ContractModel):
    answer: int = Field(ge=1, description="The number of the answer in the group")
    keep: bool
    condition: str | None = Field(
        default=None,
        max_length=300,
        description="When this answer is right, such as “in Bavaria”. It is written behind the "
        "question",
    )

    @field_validator("condition")
    @classmethod
    def _clean(cls, value: str | None) -> str | None:
        return " ".join(value.split()).strip("()") or None if value else None


class Choice(ContractModel):
    """What to do with each answer of a contradiction."""

    answers: tuple[AnswerChoice, ...] = Field(min_length=2, max_length=200)
    comment: str = Field(default="", max_length=2000)
    send_back: bool = Field(
        default=False,
        description="The documents of the answers that are left out were read badly. They go back "
        "to the documents that a person has to check",
    )


class MergeOne(ContractModel):
    name: str
    keep: str | None = Field(default=None, description="The row to keep. Empty: the suggested one")


@dataclass(frozen=True, slots=True, kw_only=True)
class CopiesStatus:
    rows_checked: int
    # Groups of copies that are not merged.
    copies: int
    # Rows that a merge would leave out.
    spare_rows: int
    merged: int
    contradictions: int
    # Answers that differ and that nobody has compared.
    unclear: int
    decisions: int
    # False when a question had too many different answers to compare all of them.
    complete: bool
    checked_at: datetime | None
    # The rows, a decision or a document changed after the check.
    out_of_date: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class GroupRow:
    row: DatasetRow
    left_out: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class GroupAnswer:
    number: int
    rows: tuple[GroupRow, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class RowGroup:
    name: str
    number: int
    kind: GroupKind
    merged: bool
    reason: str
    answers: tuple[GroupAnswer, ...]
    # Copies only: the row that is worth keeping most.
    suggested: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class RuledAnswer:
    number: int
    keep: bool
    condition: str | None
    rows: tuple[GroupRow, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class Ruling:
    id: str
    state: RulingState
    dismissed: bool
    sent_back: bool
    comment: str
    decided_by: str
    decided_at: datetime
    ended: str | None
    answers: tuple[RuledAnswer, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class _Source:
    document_id: str
    name: str
    # The version that the row cites.
    version: str
    # The version that the document had when the decision was made. Empty when it was not there.
    now: str


@dataclass(frozen=True, slots=True, kw_only=True)
class _Ruled:
    """One answer of an active decision."""

    ruling_key: int
    number: int
    keep: bool
    condition: str | None
    context: bytes
    answer: bytes
    marks: tuple[bytes, bytes, bytes]
    sources: tuple[_Source, ...]


@dataclass(slots=True, kw_only=True)
class _Row:
    """A row of the version that can take part."""

    rev: int
    row_key: int
    row_id: str
    content: bytes
    answer: bytes
    context: bytes
    left_out: str | None
    # A person put it back, so no decision leaves it out again.
    kept: bool
    ruled: _Ruled | None = None


def _taking_part[*T](query: Select[*T], version_key: int, *others: LeftOutReason) -> Select[*T]:
    """Only members with one question and one answer that are in the version, or are a copy.

    `others` are more reasons for which a row may be left out.
    """
    m, a = MemberRecord, AnswerMarkRecord
    return query.join(a, a.rev == m.rev).where(
        m.version_key == version_key,
        a.content.is_not(None),
        m.left_out.is_(None) | m.left_out.in_([r.value for r in (COPY, *others)]),
    )


def _context_of(rows: Mapping[int, _Row], rev: int) -> bytes | None:
    found = rows.get(rev)
    return None if found is None else found.context


def _counter(scope: str) -> str:
    return f"decisions {scope}"


def marks_of(row: DatasetRow) -> tuple[bytes, bytes, bytes] | None:
    """The marks of the whole text, of the answer, and of what stands before the question.

    None for a row that takes no part: a pair, a conversation with several questions, and a row
    that teaches something else than an answer.
    """
    asked = [m for m in row.messages if m.role == "user"]
    if (
        row.kind is not RowKind.CHAT
        or row.purpose is not RowPurpose.ANSWER
        or len(asked) != 1
        or row.messages[-1].role != "assistant"
    ):
        return None
    before = "\n".join(m.content or "" for m in row.messages if m.role not in ("user", "assistant"))
    after = row.messages[row.messages.index(asked[0]) + 1 :]
    answer = text_of(after)
    question = asked[0].content or ""
    return alike.content_key(question, answer), alike.answer_key(answer), similar.text_key(before)


def question_of(row: DatasetRow) -> str:
    return next((m.content or "" for m in row.messages if m.role == "user"), "")


def answer_of(row: DatasetRow) -> str:
    return text_of([m for m in row.messages if m.role != "user" and m.role != "system"])


def with_condition(question: str, condition: str) -> str:
    return f"{question.rstrip()} ({condition})"


def _worth(row: DatasetRow) -> tuple[bool, ...]:
    """What makes a row better to keep than its copies, the most important first."""
    return (
        row.review in (ReviewState.ACCEPTED, ReviewState.EDITED),
        row.check is CheckResult.PASSED,
        not row.synthetic,
        row.origin is not RowOrigin.TEACHER,
        bool(row.citations),
    )


def suggest(rows: Sequence[DatasetRow]) -> DatasetRow:
    """The copy that is worth keeping most: a person or a judge confirmed it, and it is real."""
    return max(rows, key=lambda r: (*_worth(r), -r.position))


class CopiesService:
    def __init__(self, datasets: DatasetsService) -> None:
        self._datasets = datasets

    # The check

    def check(self, version_id: str) -> CopiesStatus:
        """Apply the decisions to every row of a draft, then group the rows that ask the same.

        Nothing happens when the last check still holds, and nothing in a frozen version.
        """
        if self._is_frozen(version_id):
            return self.status(version_id)
        self._end_outdated(version_id)
        self._take_conditions_back(version_id)
        while True:
            with self._datasets.reading() as session:
                version, dataset = self._datasets.find(session, version_id)
                scope = scope_of(dataset)
                changes, decisions = version.changes, self._decisions(session, scope)
                last = session.get(GroupCheckRecord, version.key)
                if last is not None and (last.changes, last.decisions) == (changes, decisions):
                    break
            self._mark(version_id)
            with self._datasets.reading() as session:
                rows = self._rows(session, version_id)
                self._match(session, version.key, scope, rows)
            if self._apply(version_id, rows):
                # The rows are different now, so everything is read again.
                continue
            with self._datasets.reading() as session:
                judged = self._judged(session, scope)
                active = {r.rev: r for r in rows.values() if r.left_out in (None, COPY)}
                pairs = [
                    *overlap.near_pairs(
                        session,
                        _taking_part(select(MemberRecord.rev), version.key),
                        partial(_context_of, active),
                    ),
                    *self._judged_pairs(session, scope, active),
                ]
                groups = alike.find_groups(
                    {
                        rev: Member(
                            rev=rev,
                            content=r.content,
                            answer=r.answer,
                            context=r.context,
                            active=r.left_out is None,
                            kept_by=(r.ruled.ruling_key, r.ruled.number)
                            if r.ruled is not None and r.ruled.keep
                            else None,
                        )
                        for rev, r in active.items()
                    },
                    pairs,
                    judged,
                    lambda revs: self._answers(session, revs),
                )
            self._save(version_id, changes, decisions, rows, active, groups)
        return self.status(version_id)

    def _is_frozen(self, version_id: str) -> bool:
        with self._datasets.reading() as session:
            version, _ = self._datasets.find(session, version_id)
            return version.state != VersionState.DRAFT

    @staticmethod
    def count_up(session: Session, scope: str) -> None:
        """Note that decisions or comparisons changed, so that saved results are old."""
        store.count_up(session, _counter(scope))

    @staticmethod
    def _decisions(session: Session, scope: str) -> int:
        found = select(CounterRecord.value).where(CounterRecord.name == _counter(scope))
        return session.scalar(found) or 0

    def _mark(self, version_id: str) -> None:
        """Make the marks of rows that have none yet.

        It goes through the rows once, in order. Asked for "any row without a mark" each time, the
        database would look at all the rows that have one again, and a version can have millions.
        """
        m, a = MemberRecord, AnswerMarkRecord
        done = -1
        while True:
            with self._datasets.session() as session:
                version, dataset = self._datasets.find(session, version_id)
                store.lock(session, dataset.id)
                found = session.execute(
                    store.member_query()
                    .outerjoin(a, a.rev == m.rev)
                    .where(m.version_key == version.key, m.position > done, a.rev.is_(None))
                    .order_by(m.position)
                    .limit(store.BATCH)
                ).all()
                if not found:
                    return
                done = found[-1].position
                records = {}
                for place, row in zip(found, store.load(session, found), strict=True):
                    content, answer, context = marks_of(row) or (None, None, None)
                    records[place.rev] = {
                        "rev": place.rev,
                        "content": content,
                        "answer": answer,
                        "context": context,
                    }
                session.execute(insert(a), list(records.values()))

    def _rows(self, session: Session, version_id: str) -> dict[int, _Row]:
        """The rows that can take part, by `rev`. The text of a blind test case is shown nowhere,
        so it takes no part."""
        m, r, a = MemberRecord, RowRecord, AnswerMarkRecord
        version, _ = self._datasets.find(session, version_id)
        hidden = self._datasets.hidden_rows()
        query = select(
            m.rev, m.row_key, r.row_id, a.content, a.answer, a.context, m.left_out, m.kept
        ).join(r, r.rev == m.rev)
        return {
            f.rev: _Row(
                rev=f.rev,
                row_key=f.row_key,
                row_id=f.row_id,
                content=f.content,
                answer=f.answer,
                context=f.context,
                left_out=f.left_out,
                kept=bool(f.kept),
            )
            for f in session.execute(
                _taking_part(query, version.key, CONTRADICTS).order_by(m.position)
            )
            if f.row_id not in hidden
        }

    # Decisions and rows

    @staticmethod
    def _active(session: Session, scope: str) -> list[_Ruled]:
        a, r = RulingAnswerRecord, RulingRecord
        return [
            _Ruled(
                ruling_key=f.ruling_key,
                number=f.number,
                keep=f.keep,
                condition=f.condition,
                context=f.context,
                answer=f.answer,
                marks=(f.sketch, f.numbers, f.words),
                sources=tuple(_Source(**source) for source in json.loads(f.sources)),
            )
            for f in session.scalars(
                select(a)
                .join(r, r.key == a.ruling_key)
                .where(r.scope == scope, r.state == RulingState.ACTIVE.value)
                # The newest decision comes first.
                .order_by(a.ruling_key.desc(), a.number)
            )
        ]

    def _match(
        self, session: Session, version_key: int, scope: str, rows: Mapping[int, _Row]
    ) -> None:
        """Find the decision that holds for each row."""
        ruled = self._active(session, scope)
        if not ruled or not rows:
            return
        finder = similar.Finder(
            similar.Marks.of(
                [r.marks[0] for r in ruled],
                [r.marks[1] for r in ruled],
                [r.marks[2] for r in ruled],
            )
        )
        asks: dict[int, dict[int, list[_Ruled]]] = defaultdict(lambda: defaultdict(list))
        query = _taking_part(select(MemberRecord.rev), version_key, CONTRADICTS)
        for revs, marks in overlap.marks_of_rows(session, query):
            for own, other, _ in finder.near(marks):
                row = rows.get(int(revs[other]))
                if row is not None and row.context == ruled[own].context:
                    asks[row.rev][ruled[own].ruling_key].append(ruled[own])
        cited = self._cited(session, sorted(asks))
        for rev, decisions in asks.items():
            for key in sorted(decisions, reverse=True):
                if found := self._answer_for(rows[rev], decisions[key], cited.get(rev, set())):
                    rows[rev].ruled = found
                    break

    @staticmethod
    def _answer_for(
        row: _Row, answers: Sequence[_Ruled], cited: set[tuple[str, str]]
    ) -> _Ruled | None:
        """The answer of a decision that a row gives, or that its documents gave."""
        for answer in answers:
            if answer.answer == row.answer:
                return answer
        from_it = {
            answer.number: answer
            for answer in answers
            if cited & {(s.document_id, s.version) for s in answer.sources}
        }
        # When both answers come from one document, its version says nothing.
        return (
            next(iter(from_it.values())) if len({a.keep for a in from_it.values()}) == 1 else None
        )

    @staticmethod
    def _cited(session: Session, revs: Sequence[int]) -> dict[int, set[tuple[str, str]]]:
        out: dict[int, set[tuple[str, str]]] = defaultdict(set)
        for part in batched(revs, store.BATCH):
            for rev, document_id, version in session.execute(
                select(RowPassage.rev, PassageRow.document_id, PassageRow.document_version)
                .join(PassageRow, PassageRow.key == RowPassage.passage_key)
                .where(RowPassage.rev.in_(part))
            ):
                out[rev].add((document_id, version))
        return out

    def _apply(self, version_id: str, rows: Mapping[int, _Row]) -> bool:
        """Leave out what a decision rules out, put back what none does, and write conditions."""
        out = [
            r.row_id
            for r in rows.values()
            if r.ruled is not None and not r.ruled.keep and r.left_out is None and not r.kept
        ]
        back = [
            r.row_id
            for r in rows.values()
            if r.left_out == CONTRADICTS and (r.ruled is None or r.ruled.keep)
        ]
        limited = [
            (r.row_id, r.ruled.condition)
            for r in rows.values()
            if r.ruled is not None and r.ruled.keep and r.ruled.condition and r.left_out is None
        ]
        changed = self._datasets.set_left_out(version_id, out, CONTRADICTS) if out else 0
        changed += self._datasets.set_left_out(version_id, back, None) if back else 0
        for row_id, condition in limited:
            changed += self._write_condition(version_id, row_id, condition)
        return changed > 0

    def _write_condition(self, version_id: str, row_id: str, condition: str) -> bool:
        def changed(question: str) -> str:
            return (
                question
                if question.endswith(f"({condition})")
                else with_condition(question, condition)
            )

        return self._change_question(version_id, row_id, changed)

    def _take_conditions_back(self, version_id: str) -> None:
        """Remove the conditions of decisions that do not hold any more."""
        d, r, a, m = RuledRecord, RulingRecord, RulingAnswerRecord, MemberRecord
        with self._datasets.reading() as session:
            version, _ = self._datasets.find(session, version_id)
            found = session.execute(
                select(RowRecord.row_id, a.condition)
                .join(m, m.rev == RowRecord.rev)
                .join(d, (d.version_key == m.version_key) & (d.row_key == m.row_key))
                .join(r, r.key == d.ruling_key)
                .join(a, (a.ruling_key == d.ruling_key) & (a.number == d.number))
                .where(
                    m.version_key == version.key,
                    r.state != RulingState.ACTIVE.value,
                    a.condition.is_not(None),
                )
                .distinct()
            ).all()
        for row_id, condition in found:
            ending = f"({condition})"
            self._change_question(
                version_id, row_id, lambda q, end=ending: q.removesuffix(end).rstrip()
            )

    def _change_question(self, version_id: str, row_id: str, change: Any) -> bool:
        with self._datasets.session() as session:
            version, dataset = self._datasets.find_draft(session, version_id)
            found = self._datasets.member(session, version.key, row_id)
            row = store.load(session, [found])[0]
            messages = tuple(
                replace(m, content=change(m.content or "")) if m.role == "user" else m
                for m in row.messages
            )
            if messages == row.messages:
                return False
            self._datasets.write_edit(session, version, found, messages=messages)
            store.touch(session, version.key)
            self._datasets.audit.record(
                "datasets.row_edited",
                "dataset_row",
                row_id,
                {"version_id": version_id, "reason": "condition of a decision"},
                project_id=dataset.project_id,
                session=session,
            )
            return True

    def _end_outdated(self, version_id: str) -> None:
        """End decisions whose documents have a new version, so that their groups open again."""
        with self._datasets.reading() as session:
            _, dataset = self._datasets.find(session, version_id)
            scope = scope_of(dataset)
            changed = self._outdated(session, scope)
        if not changed:
            return
        with self._datasets.session() as session:
            for key, name in changed.items():
                ruling = session.get_one(RulingRecord, key)
                if ruling.state == RulingState.ACTIVE:
                    self._end(
                        session,
                        ruling,
                        RulingState.OUTDATED,
                        f"“{name}” has a new version since this decision.",
                        dataset,
                    )

    def _outdated(self, session: Session, scope: str) -> dict[int, str]:
        """The active decisions with a changed document, and the name of that document."""
        ruled = self._active(session, scope)
        known = documents_of(
            self._datasets.sources, (s.document_id for r in ruled for s in r.sources)
        )
        found: dict[int, str] = {}
        for answer in ruled:
            for source in answer.sources:
                if source.now and _version(known.get(source.document_id)) != source.now:
                    found.setdefault(answer.ruling_key, source.name)
        return found

    def _end(
        self,
        session: Session,
        ruling: RulingRecord,
        state: RulingState,
        why: str,
        dataset: DatasetRecord,
    ) -> None:
        ruling.state, ruling.ended = state.value, why
        self.count_up(session, ruling.scope)
        self._datasets.audit.record(
            "datasets.contradiction_reopened",
            "dataset_decision",
            ruling.id,
            {"reason": state.value},
            project_id=dataset.project_id,
            session=session,
        )

    # What a judge said

    @staticmethod
    def _judged(session: Session, scope: str) -> dict[bytes, tuple[Relation, str]]:
        c = ComparedRecord
        return {
            f.pair: (Relation(f.relation), f.reason)
            for f in session.execute(select(c.pair, c.relation, c.reason).where(c.scope == scope))
        }

    @staticmethod
    def _judged_pairs(
        session: Session, scope: str, rows: Mapping[int, _Row]
    ) -> list[tuple[int, int]]:
        """Rows with other words that ask the same, as a judge said."""
        c = ComparedRecord
        by_content: dict[bytes, int] = {}
        for rev, row in rows.items():
            by_content.setdefault(row.content, rev)
        return [
            (by_content[f.first], by_content[f.second])
            for f in session.execute(
                select(c.first, c.second).where(
                    c.scope == scope,
                    c.relation.not_in(
                        [r.value for r in (Relation.OTHER_QUESTION, Relation.UNCLEAR)]
                    ),
                )
            )
            if f.first in by_content and f.second in by_content
        ]

    def _answers(self, session: Session, revs: Sequence[int]) -> dict[int, str]:
        return {rev: answer_of(row) for rev, row in self.load_revs(session, revs).items()}

    @staticmethod
    def load_revs(session: Session, revs: Iterable[int]) -> dict[int, DatasetRow]:
        """Rows by their `rev`, without what belongs to a version."""
        out: dict[int, DatasetRow] = {}
        for part in batched(dict.fromkeys(revs), store.BATCH):
            found = session.execute(
                store.member_query().where(
                    MemberRecord.rev.in_(part),
                )
            ).all()
            once = {f.rev: f for f in found}
            out |= dict(zip(once, store.load(session, list(once.values())), strict=True))
        return out

    # What the check found

    def _save(
        self,
        version_id: str,
        changes: int,
        decisions: int,
        rows: Mapping[int, _Row],
        active: Mapping[int, _Row],
        groups: alike.Groups,
    ) -> None:
        records: list[dict[str, Any]] = []
        members: list[dict[str, Any]] = []

        def add(kind: GroupKind, answers: Sequence[Sequence[int]], reason: str) -> None:
            keys = [[active[rev].row_key for rev in revs] for revs in answers]
            name = hashlib.sha256(
                json.dumps(
                    [kind is GroupKind.COPIES, sorted(k for some in keys for k in some)]
                ).encode()
            ).hexdigest()[:16]
            still = sum(active[rev].left_out is None for revs in answers for rev in revs)
            records.append(
                {
                    "name": name,
                    "number": len(records) + 1,
                    "kind": kind.value,
                    "merged": kind is GroupKind.COPIES and still < 2,
                    "reason": reason,
                }
            )
            members.extend(
                {"name": name, "row_key": key, "answer": number}
                for number, some in enumerate(keys, start=1)
                for key in some
            )

        for conflict in sorted(groups.conflicts, key=lambda c: (not c.certain, c.answers)):
            kind = GroupKind.CONTRADICTION if conflict.certain else GroupKind.UNCLEAR
            add(kind, conflict.answers, conflict.reason)
        for copies in sorted(groups.copies, key=lambda c: (-len(c.revs), c.revs)):
            add(GroupKind.COPIES, [copies.revs], "")
        with self._datasets.session() as session:
            version, dataset = self._datasets.find(session, version_id)
            key = version.key
            store.lock(session, dataset.id)
            self.forget(session, key)
            here = {"version_key": key}
            for table, values in (
                (GroupRecord, records),
                (GroupRowRecord, members),
                (
                    RuledRecord,
                    [
                        {
                            "row_key": r.row_key,
                            "ruling_key": r.ruled.ruling_key,
                            "number": r.ruled.number,
                        }
                        for r in rows.values()
                        if r.ruled is not None
                    ],
                ),
            ):
                for part in batched(values, 5000):
                    session.execute(insert(table), [here | value for value in part])
            session.add(
                GroupCheckRecord(
                    version_key=key,
                    changes=changes,
                    decisions=decisions,
                    rows_checked=len(active),
                    complete=groups.complete,
                    checked_at=self._datasets.now(),
                )
            )

    @staticmethod
    def forget(session: Session, version_key: int) -> None:
        """Delete what the last check of a version found."""
        for table in (GroupRowRecord, GroupRecord, RuledRecord, GroupCheckRecord):
            session.execute(delete(table).where(table.version_key == version_key))

    def status(self, version_id: str) -> CopiesStatus:
        g = GroupRecord
        with self._datasets.reading() as session:
            version, dataset = self._datasets.find(session, version_id)
            scope = scope_of(dataset)
            last = session.get(GroupCheckRecord, version.key)
            counts = {
                (kind, merged): count
                for kind, merged, count in session.execute(
                    select(g.kind, g.merged, func.count())
                    .where(g.version_key == version.key)
                    .group_by(g.kind, g.merged)
                )
            }
            copies = counts.get((GroupKind.COPIES, False), 0)
            decided = session.scalar(
                select(func.count(RuledRecord.ruling_key.distinct())).where(
                    RuledRecord.version_key == version.key
                )
            )
            return CopiesStatus(
                rows_checked=0 if last is None else last.rows_checked,
                copies=copies,
                spare_rows=self._spare(session, version.key) - copies,
                merged=counts.get((GroupKind.COPIES, True), 0),
                contradictions=counts.get((GroupKind.CONTRADICTION, False), 0),
                unclear=counts.get((GroupKind.UNCLEAR, False), 0),
                decisions=decided or 0,
                complete=last is None or last.complete,
                checked_at=None if last is None else last.checked_at,
                out_of_date=version.state == VersionState.DRAFT
                and (
                    last is None
                    or (last.changes, last.decisions)
                    != (version.changes, self._decisions(session, scope))
                    or bool(self._outdated(session, scope))
                ),
            )

    @staticmethod
    def _spare(session: Session, version_key: int) -> int:
        """The rows in groups of copies that are not merged."""
        g, w, m = GroupRecord, GroupRowRecord, MemberRecord
        return (
            session.scalar(
                select(func.count())
                .select_from(w)
                .join(g, (g.version_key == w.version_key) & (g.name == w.name))
                .join(m, (m.version_key == w.version_key) & (m.row_key == w.row_key))
                .where(
                    w.version_key == version_key,
                    g.kind == GroupKind.COPIES.value,
                    g.merged.is_(False),
                    m.left_out.is_(None),
                )
            )
            or 0
        )

    @staticmethod
    def open_count(session: Session, version_key: int) -> tuple[int, int]:
        """Contradictions, and answers that nobody has compared, of the last check."""
        g = GroupRecord
        found = {
            kind: count
            for kind, count in session.execute(
                select(g.kind, func.count())
                .where(g.version_key == version_key, g.kind.in_(CONFLICTS))
                .group_by(g.kind)
            )
        }
        return found.get(GroupKind.CONTRADICTION, 0), found.get(GroupKind.UNCLEAR, 0)

    def groups(
        self,
        version_id: str,
        kinds: Sequence[GroupKind],
        *,
        merged: bool | None = None,
        after: int = 0,
        limit: int = 50,
    ) -> list[RowGroup]:
        g = GroupRecord
        with self._datasets.reading() as session:
            version, _ = self._datasets.find(session, version_id)
            query = (
                select(g)
                .where(
                    g.version_key == version.key,
                    g.kind.in_([k.value for k in kinds]),
                    g.number > after,
                )
                .order_by(g.number)
                .limit(limit)
            )
            if merged is not None:
                query = query.where(g.merged.is_(merged))
            return self._load(session, version.key, session.scalars(query).all())

    def _load(
        self, session: Session, version_key: int, groups: Sequence[GroupRecord]
    ) -> list[RowGroup]:
        w = GroupRowRecord
        places = session.execute(
            select(w.name, w.answer, w.row_key)
            .where(w.version_key == version_key, w.name.in_([g.name for g in groups]))
            .order_by(w.name, w.answer, w.row_key)
        ).all()
        rows = self._members(session, version_key, [p.row_key for p in places])
        by_group: dict[str, dict[int, list[GroupRow]]] = defaultdict(lambda: defaultdict(list))
        for place in places:
            if place.row_key in rows:
                by_group[place.name][place.answer].append(rows[place.row_key])
        out = []
        for group in groups:
            answers = by_group[group.name]
            copies = [r.row for some in answers.values() for r in some]
            is_copies = group.kind == GroupKind.COPIES
            out.append(
                RowGroup(
                    name=group.name,
                    number=group.number,
                    kind=GroupKind(group.kind),
                    merged=group.merged,
                    reason=group.reason,
                    answers=tuple(
                        GroupAnswer(number=number, rows=tuple(some))
                        for number, some in sorted(answers.items())
                    ),
                    suggested=suggest(copies).row_id if is_copies and copies else None,
                )
            )
        return out

    @staticmethod
    def _members(
        session: Session, version_key: int, row_keys: Iterable[int]
    ) -> dict[int, GroupRow]:
        out: dict[int, GroupRow] = {}
        for part in batched(dict.fromkeys(row_keys), store.BATCH):
            found = session.execute(
                store.member_query().where(
                    MemberRecord.version_key == version_key, MemberRecord.row_key.in_(part)
                )
            ).all()
            for place, row in zip(found, store.load(session, found), strict=True):
                out[place.row_key] = GroupRow(row=row, left_out=place.left_out)
        return out

    def _find(
        self, session: Session, version_id: str, name: str
    ) -> tuple[VersionRecord, DatasetRecord, RowGroup]:
        version, dataset = self._datasets.find_draft(session, version_id)
        group = session.get(GroupRecord, (version.key, name))
        if group is None:
            raise GroupGoneError(
                "These rows are not in one group any more, because something changed.",
                next_step="Look at the list again.",
            )
        return version, dataset, self._load(session, version.key, [group])[0]

    def _names(self, version_id: str, kind: GroupKind) -> Sequence[str]:
        """The groups of one kind that wait for a person."""
        g = GroupRecord
        with self._datasets.reading() as session:
            version, _ = self._datasets.find_draft(session, version_id)
            return session.scalars(
                select(g.name)
                .where(g.version_key == version.key, g.kind == kind.value, g.merged.is_(False))
                .order_by(g.number)
            ).all()

    # Copies

    def merge(self, version_id: str, wanted: Sequence[MergeOne] | None = None) -> int:
        """Keep one row of each group, and leave its copies out. Without `wanted`, of all groups."""
        self.check(version_id)
        if wanted is None:
            wanted = [MergeOne(name=name) for name in self._names(version_id, GroupKind.COPIES)]
        with self._datasets.reading() as session:
            out: list[str] = []
            back: list[str] = []
            for one in wanted:
                _, _, group = self._find(session, version_id, one.name)
                keep = one.keep or group.suggested
                rows = [r for answer in group.answers for r in answer.rows]
                if group.kind is not GroupKind.COPIES or keep not in {r.row.row_id for r in rows}:
                    raise DecisionNotPossibleError(
                        "The row to keep is not one of these copies.",
                        next_step="Choose one of the rows in the group.",
                    )
                out += [r.row.row_id for r in rows if r.row.row_id != keep and r.left_out is None]
                back += [r.row.row_id for r in rows if r.row.row_id == keep and r.left_out]
        if back:
            self._datasets.set_left_out(version_id, back, None)
        count = self._datasets.set_left_out(version_id, out, COPY) if out else 0
        if count or back:
            self._datasets.after_edit(version_id)
        return count

    def unmerge(self, version_id: str, names: Sequence[str]) -> int:
        """Put the copies of these groups back."""
        self.check(version_id)
        with self._datasets.reading() as session:
            out = [
                r.row.row_id
                for name in names
                for answer in self._find(session, version_id, name)[2].answers
                for r in answer.rows
                if r.left_out == COPY
            ]
        count = self._datasets.set_left_out(version_id, out, None) if out else 0
        if count:
            self._datasets.after_edit(version_id)
        return count

    # Contradictions

    def decide(self, version_id: str, name: str, choice: Choice) -> Ruling:
        """Say which answers stay. It holds for all rows with these answers, also later ones."""
        with self._datasets.reading() as session:
            _, _, group = self._find(session, version_id, name)
        chosen = {it.answer: it for it in choice.answers}
        if group.kind is GroupKind.COPIES or sorted(chosen) != [a.number for a in group.answers]:
            raise DecisionNotPossibleError(
                "The decision does not name each answer once.",
                next_step="Say for each answer whether it stays.",
            )
        kept = [it for it in choice.answers if it.keep]
        if len(kept) > 1 and sum(it.condition is None for it in kept) > 1:
            raise DecisionNotPossibleError(
                "Two answers stay, and nothing says when each one is right.",
                next_step="Write a condition for them, such as “in Bavaria”. When they do not "
                "contradict each other, say that it is no contradiction.",
            )
        if choice.send_back and len(kept) == len(choice.answers):
            raise DecisionNotPossibleError(
                "No answer is left out, so no document can be sent back.",
                next_step="Leave out the answer that comes from the document that was read badly.",
            )
        if choice.send_back:
            wrong = [r.row for a in group.answers if not chosen[a.number].keep for r in a.rows]
            self._send_back(wrong, choice.comment.strip() or group.reason)
        ruling_id = self._write(version_id, group, chosen, choice)
        self.check(version_id)
        self._datasets.after_edit(version_id)
        return self.ruling(version_id, ruling_id)

    def dismiss(
        self, version_id: str, names: Sequence[str] | None = None, comment: str = ""
    ) -> int:
        """Say that these are no contradictions. They do not come back.

        Without `names` it is about all answers that nobody has compared. A contradiction that a
        rule or a judge found has to be named.
        """
        if names is None:
            names = self._names(version_id, GroupKind.UNCLEAR)
        for name in dict.fromkeys(names):
            with self._datasets.reading() as session:
                _, _, group = self._find(session, version_id, name)
            if group.kind is GroupKind.COPIES:
                raise DecisionNotPossibleError(
                    "These rows are copies, and no contradiction.", next_step="Merge them."
                )
            chosen = {a.number: AnswerChoice(answer=a.number, keep=True) for a in group.answers}
            self._write(version_id, group, chosen, None, comment)
        self.check(version_id)
        self._datasets.after_edit(version_id)
        return len(names)

    def _write(
        self,
        version_id: str,
        group: RowGroup,
        chosen: Mapping[int, AnswerChoice],
        choice: Choice | None,
        comment: str = "",
    ) -> str:
        comment = (choice.comment if choice is not None else comment).strip()
        known = documents_of(
            self._datasets.sources,
            (c.document_id for a in group.answers for r in a.rows for c in r.row.citations),
        )
        ruling_id = new_id()
        with self._datasets.session() as session:
            version, dataset = self._datasets.find_draft(session, version_id)
            scope = scope_of(dataset)
            keys = [
                key
                for (key,) in session.execute(
                    select(MemberRecord.row_key)
                    .join(RowRecord, RowRecord.rev == MemberRecord.rev)
                    .where(
                        MemberRecord.version_key == version.key,
                        RowRecord.row_id.in_([r.row.row_id for a in group.answers for r in a.rows]),
                    )
                )
            ]
            # An older decision about the same rows ends with this one.
            for old in session.scalars(
                select(RulingRecord)
                .join(RuledRecord, RuledRecord.ruling_key == RulingRecord.key)
                .where(
                    RuledRecord.version_key == version.key,
                    RuledRecord.row_key.in_(keys),
                    RulingRecord.state == RulingState.ACTIVE.value,
                )
            ).unique():
                old.state, old.ended = RulingState.REPLACED.value, "A later decision replaced it."
            # A person put some of these rows back before. This decision is the later one.
            session.execute(
                update(MemberRecord)
                .where(
                    MemberRecord.version_key == version.key,
                    MemberRecord.row_key.in_(keys),
                    MemberRecord.check != CheckResult.FAILED.value,
                )
                .values(kept=False)
                .execution_options(synchronize_session=False)
            )
            ruling = RulingRecord(
                id=ruling_id,
                scope=scope,
                state=RulingState.ACTIVE.value,
                dismissed=choice is None,
                sent_back=choice is not None and choice.send_back,
                comment=comment,
                decided_by=self._datasets.user(),
                decided_at=self._datasets.now(),
                ended=None,
            )
            session.add(ruling)
            session.flush()
            place = 0
            for answer in group.answers:
                it = chosen[answer.number]
                for row, marks in self._to_mark(session, version.key, answer, it.condition):
                    place += 1
                    session.add(
                        RulingAnswerRecord(
                            ruling_key=ruling.key,
                            place=place,
                            number=answer.number,
                            keep=it.keep,
                            condition=it.condition,
                            sources=json.dumps(
                                [
                                    {
                                        "document_id": c.document_id,
                                        "name": c.document_name,
                                        "version": c.document_version,
                                        "now": _version(known.get(c.document_id)),
                                    }
                                    for c in row.citations
                                ],
                                ensure_ascii=False,
                            ),
                            **marks,
                        )
                    )
            self.count_up(session, scope)
            self._datasets.audit.record(
                "datasets.contradiction_decided",
                "dataset_decision",
                ruling_id,
                {
                    "version_id": version_id,
                    "answers": len(group.answers),
                    "kept": sum(it.keep for it in chosen.values()),
                    "dismissed": choice is None,
                    "sent_back": ruling.sent_back,
                },
                project_id=dataset.project_id,
                session=session,
            )
        return ruling_id

    @staticmethod
    def _to_mark(
        session: Session, version_key: int, answer: GroupAnswer, condition: str | None
    ) -> list[tuple[DatasetRow, dict[str, bytes]]]:
        """The marks that a decision keeps of an answer: those of its questions, and of the same
        questions with the condition behind them."""
        m, r, a, k = MemberRecord, RowRecord, AnswerMarkRecord, SketchRecord
        rows = {it.row.row_id: it.row for it in answer.rows[:_MARKED]}
        found = session.execute(
            select(r.row_id, a.context, a.answer, k.numbers, k.words, k.sketch)
            .join(m, m.rev == r.rev)
            .join(a, a.rev == r.rev)
            .join(k, k.rev == r.rev)
            .where(m.version_key == version_key, r.row_id.in_(rows))
            .order_by(m.position)
        ).all()
        out = [(rows[f.row_id], {"context": f.context, "answer": f.answer}) for f in found]
        marks = [{"numbers": f.numbers, "words": f.words, "sketch": f.sketch} for f in found]
        if condition is not None:
            texts = [with_condition(question_of(row), condition) for row, _ in out]
            marks += [
                {
                    "numbers": similar.numbers_key(text),
                    "words": similar.words_mark(text),
                    "sketch": similar.to_bytes(sketch),
                }
                for text, sketch in zip(texts, similar.sketch(texts), strict=True)
            ]
        return [(row, both | m) for (row, both), m in zip(cycle(out), marks, strict=False)]

    def _send_back(self, rows: Sequence[DatasetRow], reason: str) -> None:
        """Put the documents of these rows back into the queue of documents to check (SRC-9)."""
        documents = dict.fromkeys(c.document_id for row in rows for c in row.citations)
        if not documents:
            raise DecisionNotPossibleError(
                "This answer names no document, so none can be sent back.",
                next_step="Leave the answer out without sending something back.",
            )
        for document_id in documents:
            try:
                self._datasets.sources.send_to_review(document_id, reason[:LONGEST_REASON])
            except (DocumentNotFoundError, TextNotAvailableError) as error:
                raise DecisionNotPossibleError(str(error), next_step=error.next_step) from None

    def _view(
        self, session: Session, version_key: int, rulings: Sequence[RulingRecord]
    ) -> list[Ruling]:
        a, d = RulingAnswerRecord, RuledRecord
        keys = [r.key for r in rulings]
        places = session.execute(
            select(d.ruling_key, d.number, d.row_key)
            .where(d.version_key == version_key, d.ruling_key.in_(keys))
            .order_by(d.row_key)
        ).all()
        rows = self._members(session, version_key, [p.row_key for p in places])
        by_answer: dict[tuple[int, int], list[GroupRow]] = defaultdict(list)
        for place in places:
            if place.row_key in rows:
                by_answer[place.ruling_key, place.number].append(rows[place.row_key])
        answers: dict[int, list[RuledAnswer]] = defaultdict(list)
        for it in session.execute(
            select(a.ruling_key, a.number, a.keep, a.condition)
            .where(a.ruling_key.in_(keys))
            .distinct()
            .order_by(a.ruling_key, a.number)
        ):
            if found := by_answer.get((it.ruling_key, it.number)):
                answers[it.ruling_key].append(
                    RuledAnswer(
                        number=it.number, keep=it.keep, condition=it.condition, rows=tuple(found)
                    )
                )
        return [
            Ruling(
                id=r.id,
                state=RulingState(r.state),
                dismissed=r.dismissed,
                sent_back=r.sent_back,
                comment=r.comment,
                decided_by=r.decided_by,
                decided_at=r.decided_at,
                ended=r.ended,
                answers=tuple(answers[r.key]),
            )
            for r in rulings
        ]

    def rulings(self, version_id: str, *, limit: int = 200) -> list[Ruling]:
        """The decisions that the last check applied to a version, the newest first."""
        with self._datasets.reading() as session:
            version, _ = self._datasets.find(session, version_id)
            found = session.scalars(
                select(RulingRecord)
                .where(
                    RulingRecord.key.in_(
                        select(RuledRecord.ruling_key).where(RuledRecord.version_key == version.key)
                    )
                )
                .order_by(RulingRecord.key.desc())
                .limit(limit)
            ).all()
            return self._view(session, version.key, found)

    def ruling(self, version_id: str, ruling_id: str) -> Ruling:
        with self._datasets.reading() as session:
            version, dataset = self._datasets.find(session, version_id)
            return self._view(session, version.key, [self._ruling(session, dataset, ruling_id)])[0]

    @staticmethod
    def _ruling(session: Session, dataset: DatasetRecord, ruling_id: str) -> RulingRecord:
        found = session.scalar(
            select(RulingRecord).where(
                RulingRecord.id == ruling_id, RulingRecord.scope == scope_of(dataset)
            )
        )
        if found is None:
            raise GroupGoneError(
                "This decision is not there any more.", next_step="Look at the list again."
            )
        return found

    def undo(self, version_id: str, ruling_id: str) -> None:
        """Take a decision back. Its rows come back into the draft, and the question opens again.

        A frozen version stays as it is.
        """
        # The version has to know which rows the decision is about.
        self.check(version_id)
        with self._datasets.session() as session:
            _, dataset = self._datasets.find_draft(session, version_id)
            ruling = self._ruling(session, dataset, ruling_id)
            if ruling.state != RulingState.ACTIVE:
                raise DecisionNotPossibleError(
                    f"This decision does not hold any more. {ruling.ended or ''}".strip(),
                    next_step="Look at the list again.",
                )
            self._end(session, ruling, RulingState.UNDONE, "A person took it back.", dataset)
        self.check(version_id)
        self._datasets.after_edit(version_id)

    # For the owner of the documents

    def note(
        self, version_id: str, names: Sequence[str] | None = None, rulings: Sequence[str] = ()
    ) -> str:
        """A text for the people who own the documents: what disagrees, where it stands, and what
        was decided. It can be sent to somebody who does not have the app.

        Without `names` it is about everything that is open or decided in this version.
        """
        g = GroupRecord
        with self._datasets.reading() as session:
            version, dataset = self._datasets.find(session, version_id)
            query = select(g).where(g.version_key == version.key, g.kind.in_(CONFLICTS))
            if names is not None:
                query = query.where(g.name.in_(names))
            groups = self._load(
                session, version.key, session.scalars(query.order_by(g.number).limit(_NOTED)).all()
            )
            decided = self._view(
                session, version.key, [self._ruling(session, dataset, it) for it in rulings]
            )
        if names is None:
            decided = [it for it in self.rulings(version_id) if not it.dismissed]
        hidden = self._datasets.hidden_rows()

        def shown(rows: Sequence[GroupRow]) -> list[DatasetRow]:
            """Nobody may read a blind test case, also not in this text."""
            return [r.row for r in rows if r.row.row_id not in hidden]

        parts = [
            _part([(shown(a.rows), None) for a in group.answers], group.reason, None)
            for group in groups
        ]
        parts += [
            _part(
                [
                    (
                        shown(a.rows),
                        "This answer was left out."
                        if not a.keep
                        else f"This answer stays, with the condition “{a.condition}”."
                        if a.condition
                        else "This answer stays.",
                    )
                    for a in it.answers
                ],
                it.comment,
                f"Decided by {it.decided_by} on {it.decided_at:%Y-%m-%d}.",
            )
            for it in decided
        ]
        if not parts:
            raise GroupGoneError(
                "There is nothing to write about.", next_step="Choose a contradiction first."
            )
        return "\n".join(
            [
                "# Documents that do not agree",
                "",
                "While training data was made from your documents, these questions got answers "
                "that do not agree. Please look which document is right, and correct the other one "
                "at its source.",
                "",
                *parts,
            ]
        )

    def forget_scope(self, session: Session, scope: str) -> None:
        """Delete all decisions and comparisons of a model line or a project."""
        keys = select(RulingRecord.key).where(RulingRecord.scope == scope)
        for table, column in (
            (RuledRecord, RuledRecord.ruling_key),
            (RulingAnswerRecord, RulingAnswerRecord.ruling_key),
        ):
            session.execute(
                delete(table).where(column.in_(keys)).execution_options(synchronize_session=False)
            )
        session.execute(delete(RulingRecord).where(RulingRecord.scope == scope))
        session.execute(delete(ComparedRecord).where(ComparedRecord.scope == scope))


def _version(document: Document | None) -> str:
    return "" if document is None else str(document.version)


def _quote(text: str) -> str:
    return "\n".join(f"> {line}" for line in text.strip().splitlines())


def _part(
    answers: Sequence[tuple[Sequence[DatasetRow], str | None]], why: str, decided: str | None
) -> str:
    """One question with its answers, as Markdown."""
    if any(not rows for rows, _ in answers):
        why = ""
    answers = [(rows, outcome) for rows, outcome in answers if rows]
    questions = dict.fromkeys(question_of(row) for rows, _ in answers for row in rows)
    lines = [f"## {' / '.join(' '.join(q.split()) for q in list(questions)[:3])}", ""]
    if why:
        lines += [why, ""]
    for number, (rows, outcome) in enumerate(answers, start=1):
        lines += [f"### Answer {number}", "", _quote(answer_of(rows[0])), ""]
        places = dict.fromkeys(
            "- "
            + ", ".join(
                part
                for part in (
                    f"{c.folder.rstrip('/')}/{c.document_name}" if c.folder else c.document_name,
                    f"version {c.document_version}",
                    None if c.page is None else f"page {c.page}",
                    c.heading,
                )
                if part
            )
            for row in rows
            for c in row.citations
        )
        lines += [*(places or ["- No document is named."]), ""]
        if outcome:
            lines += [outcome, ""]
    if decided:
        lines += [decided, ""]
    return "\n".join(lines)
