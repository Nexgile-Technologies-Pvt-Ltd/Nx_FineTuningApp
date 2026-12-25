"""The answers of the teacher in the table: save, count, and show them."""

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from itertools import batched
from typing import Any

import sqlalchemy as sa

from nx_engine.contracts.datasets import TeacherRecord
from nx_engine.contracts.distill import same_category
from nx_engine.contracts.llm import GenerateResult, Provenance
from nx_engine.core import db
from nx_engine.core.types import utc_now

from .experts import quantile
from .filters import NOT_THE_TEACHER, Finding, WhyRejected
from .models import AnswerRow, PromptRow

PARTS = 10
"""The lengths are shown for so many equal parts of the run."""
_AT_ONCE = 1000


def teacher_record(provenance: Provenance) -> TeacherRecord:
    """What has to stand beside every row that a model wrote (DAT-11)."""
    return TeacherRecord(
        model_id=provenance.model_id,
        provider=provenance.provider,
        terms_version=provenance.terms_version,
        prompt_version=provenance.prompt_version,
        approver=provenance.approved_by,
        model_version=provenance.model_version,
        terms_name=provenance.terms_name,
        approval_id=provenance.approval_id,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class Counts:
    """How far the answers are. `kept` and all numbers in `rejected` add up to `there`."""

    there: int
    kept: int
    rejected: Mapping[WhyRejected, int]
    input_tokens: int
    output_tokens: int
    cost_micros: int | None
    """None when at least one answer has no known price."""
    currency: str | None
    with_reasoning: int
    """Kept answers that hold the reasoning steps of the teacher."""

    @property
    def asked(self) -> int:
        """Answers that say something about the teacher."""
        return self.there - sum(self.rejected.get(why, 0) for why in NOT_THE_TEACHER)

    @property
    def too_many_rejected(self) -> bool:
        return self.asked > 0 and 2 * (self.asked - self.kept) > self.asked


@dataclass(frozen=True, slots=True, kw_only=True)
class LengthOfPart:
    first: int
    """The place of its first prompt."""
    last: int
    typical: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Lengths:
    """Of the answers that the teacher finished, in characters, also those that were rejected
    because of their length."""

    answers: int
    typical: int
    long: int
    parts: tuple[LengthOfPart, ...]
    """Equal parts of the run, in the order of the prompts."""


@dataclass(frozen=True, slots=True, kw_only=True)
class PartOfTheAnswers:
    """The answers to the prompts of one category."""

    category: str | None = None
    prompts: int = 0
    asked: int = 0
    kept: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_micros: int | None = 0
    """None when at least one answer has no known price."""
    currency: str | None = None


class Answers:
    def save(
        self,
        run_id: str,
        place: int,
        sample: int,
        *,
        result: GenerateResult | None = None,
        finding: Finding | None = None,
    ) -> None:
        """One answer in one write. An answer that is there already stays as it is."""
        text = "" if result is None else result.text
        with db.session() as session:
            there = session.scalar(
                sa.select(AnswerRow.key).where(
                    AnswerRow.run_id == run_id, AnswerRow.place == place, AnswerRow.sample == sample
                )
            )
            if there is not None:
                return
            session.add(
                AnswerRow(
                    run_id=run_id,
                    place=place,
                    sample=sample,
                    why=None if finding is None else finding.why.value,
                    detail=None if finding is None else finding.detail,
                    text=text,
                    reasoning=None if result is None else result.reasoning,
                    characters=len(text),
                    input_tokens=0 if result is None else result.usage.input_tokens,
                    output_tokens=0 if result is None else result.usage.output_tokens,
                    cost_micros=0 if result is None else result.cost_micros,
                    currency=None if result is None else result.currency,
                    from_cache=result is not None and result.from_cache,
                    written_with=None
                    if result is None
                    else asdict(teacher_record(result.provenance)),
                    answered_at=utc_now(),
                )
            )

    def leave_out(
        self,
        run_id: str,
        wanted: Sequence[tuple[int, int]],
        why: WhyRejected,
        detail: str | None = None,
    ) -> None:
        """Note answers that nobody asks for, so that they are counted too."""
        now = utc_now()
        with db.session() as session:
            for part in batched(wanted, _AT_ONCE):
                session.execute(
                    sa.insert(AnswerRow),
                    [
                        {
                            "run_id": run_id,
                            "place": place,
                            "sample": sample,
                            "why": why.value,
                            "detail": detail,
                            "text": "",
                            "characters": 0,
                            "input_tokens": 0,
                            "output_tokens": 0,
                            "cost_micros": 0,
                            "from_cache": False,
                            "answered_at": now,
                        }
                        for place, sample in part
                    ],
                )

    # --- read -------------------------------------------------------------------

    def there(self, run_id: str) -> set[tuple[int, int]]:
        """The place of the prompt and the number of the sample of every answer."""
        query = sa.select(AnswerRow.place, AnswerRow.sample).where(AnswerRow.run_id == run_id)
        with db.read_session() as session:
            return {(place, sample) for place, sample in session.execute(query)}

    def kept_texts(self, run_id: str, places: Sequence[int]) -> dict[int, list[str]]:
        found: dict[int, list[str]] = {}
        with db.read_session() as session:
            for part in batched(places, 500):
                query = sa.select(AnswerRow.place, AnswerRow.text).where(
                    AnswerRow.run_id == run_id, AnswerRow.place.in_(part), AnswerRow.why.is_(None)
                )
                for place, text in session.execute(query):
                    found.setdefault(place, []).append(text)
        return found

    def counts(self, run_id: str) -> Counts:
        a = AnswerRow
        query = (
            sa.select(
                a.why,
                sa.func.count(),
                sa.func.sum(a.input_tokens),
                sa.func.sum(a.output_tokens),
                sa.func.sum(a.cost_micros),
                sa.func.count(a.cost_micros),
                sa.func.max(a.currency),
                sa.func.count(a.reasoning),
            )
            .where(a.run_id == run_id)
            .group_by(a.why)
        )
        with db.read_session() as session:
            rows = session.execute(query).all()
        there = sum(row[1] for row in rows)
        priced = sum(row[5] for row in rows)
        return Counts(
            there=there,
            kept=sum(row[1] for row in rows if row[0] is None),
            rejected={
                why: count
                for why in WhyRejected
                if (count := sum(row[1] for row in rows if row[0] == why.value))
            },
            input_tokens=sum(int(row[2] or 0) for row in rows),
            output_tokens=sum(int(row[3] or 0) for row in rows),
            cost_micros=sum(int(row[4] or 0) for row in rows) if priced == there else None,
            currency=next((row[6] for row in rows if row[6]), None),
            with_reasoning=sum(row[7] for row in rows if row[0] is None),
        )

    def by_category(self, run_id: str, set_id: str) -> list[PartOfTheAnswers]:
        """Names of a category that differ only in case or spaces are one."""
        a, p = AnswerRow, PromptRow
        not_asked = a.why.in_([one.value for one in NOT_THE_TEACHER])
        query = (
            sa.select(
                p.category,
                sa.func.count(sa.distinct(a.place)),
                sa.func.count(),
                sa.func.count(sa.case((not_asked, 1))),
                sa.func.count(sa.case((a.why.is_(None), 1))),
                sa.func.sum(a.input_tokens),
                sa.func.sum(a.output_tokens),
                sa.func.sum(a.cost_micros),
                sa.func.count(a.cost_micros),
                sa.func.max(a.currency),
            )
            .join(p, sa.and_(p.set_id == set_id, p.position == a.place))
            .where(a.run_id == run_id)
            .group_by(p.category)
            .order_by(p.category)
        )
        found: dict[str, PartOfTheAnswers] = {}
        with db.read_session() as session:
            for (
                name,
                prompts,
                there,
                unasked,
                kept,
                took,
                gave,
                paid,
                priced,
                unit,
            ) in session.execute(query):
                one = found.get(same_category(name or ""), PartOfTheAnswers(category=name))
                known = one.cost_micros is not None and priced == there
                found[same_category(name or "")] = PartOfTheAnswers(
                    category=one.category,
                    prompts=one.prompts + prompts,
                    asked=one.asked + there - unasked,
                    kept=one.kept + kept,
                    input_tokens=one.input_tokens + int(took or 0),
                    output_tokens=one.output_tokens + int(gave or 0),
                    cost_micros=(one.cost_micros or 0) + int(paid or 0) if known else None,
                    currency=one.currency or unit,
                )
        return list(found.values())

    def lengths(self, run_id: str) -> Lengths | None:
        a = AnswerRow
        query = (
            sa.select(a.place, a.characters)
            .where(
                a.run_id == run_id,
                a.characters > 0,
                sa.or_(
                    a.why.is_(None),
                    a.why.in_(
                        [
                            WhyRejected.TOO_LONG.value,
                            WhyRejected.NOT_SUPPORTED.value,
                            WhyRejected.IN_TEST_DATA.value,
                        ]
                    ),
                ),
            )
            .order_by(a.place, a.sample)
        )
        with db.read_session() as session:
            found = [(place, characters) for place, characters in session.execute(query)]
        if not found:
            return None
        count = min(PARTS, len(found))
        edges = [len(found) * part // count for part in range(count + 1)]
        ordered = sorted(characters for _, characters in found)
        return Lengths(
            answers=len(found),
            typical=quantile(ordered, 0.5),
            long=quantile(ordered, 0.9),
            parts=tuple(
                LengthOfPart(
                    first=found[start][0],
                    last=found[end - 1][0],
                    typical=quantile(sorted(characters for _, characters in found[start:end]), 0.5),
                )
                for start, end in zip(edges, edges[1:], strict=False)
            ),
        )

    def page(
        self,
        run_id: str,
        *,
        kept: bool | None = None,
        why: WhyRejected | None = None,
        first: int = 0,
        last: int | None = None,
        after: int = 0,
        limit: int = 50,
    ) -> list[AnswerRow]:
        """Answers to the prompts from `first` to `last`. With `kept=False`, those that the student
        does not learn from. Answers that nobody asked for hold no text, so they are only there
        when somebody asks for that reason."""
        a = AnswerRow
        query = sa.select(a).where(a.run_id == run_id, a.key > after, a.place >= first)
        if last is not None:
            query = query.where(a.place <= last)
        if why is not None:
            query = query.where(a.why == why.value)
        elif kept is True:
            query = query.where(a.why.is_(None))
        else:
            asked = a.why.not_in([one.value for one in NOT_THE_TEACHER])
            query = query.where(asked if kept is False else sa.or_(a.why.is_(None), asked))
        with db.read_session() as session:
            return list(session.scalars(query.order_by(a.key).limit(limit)))

    def some(self, run_id: str, wanted: Collection[tuple[int, int]]) -> list[AnswerRow]:
        """By the place of the prompt and the number of the sample."""
        found: list[AnswerRow] = []
        with db.read_session() as session:
            for part in batched(sorted({place for place, _ in wanted}), 500):
                query = sa.select(AnswerRow).where(
                    AnswerRow.run_id == run_id, AnswerRow.place.in_(part)
                )
                rows = session.scalars(query.order_by(AnswerRow.key))
                found += [row for row in rows if (row.place, row.sample) in wanted]
        return found

    def without_answer(
        self, run_id: str, *, after: int | None = None, limit: int | None = None
    ) -> list[tuple[int, dict[WhyRejected, int]]]:
        """The places of the prompts for which nothing is left, with the reasons."""
        a = AnswerRow
        lost = self._lost(run_id)
        if after is not None:
            lost = lost.where(a.place > after)
        lost = lost.order_by(a.place)
        if limit is not None:
            lost = lost.limit(limit)
        query = (
            sa.select(a.place, a.why, sa.func.count())
            .where(a.run_id == run_id, a.place.in_(lost.scalar_subquery()))
            .group_by(a.place, a.why)
            .order_by(a.place)
        )
        found: dict[int, dict[WhyRejected, int]] = {}
        with db.read_session() as session:
            for place, why, count in session.execute(query):
                if why is not None:  # Always, because nothing is kept for these prompts.
                    found.setdefault(place, {})[WhyRejected(why)] = count
        return list(found.items())

    def count_without_answer(self, run_id: str) -> int:
        query = sa.select(sa.func.count()).select_from(self._lost(run_id).subquery())
        with db.read_session() as session:
            return session.scalar(query) or 0

    @staticmethod
    def _lost(run_id: str) -> sa.Select[int]:
        a = AnswerRow

        def number_of(which: sa.ColumnElement[bool]) -> sa.ColumnElement[int]:
            return sa.func.sum(sa.case((which, 1), else_=0))

        return (
            sa.select(a.place)
            .where(a.run_id == run_id)
            .group_by(a.place)
            .having(
                number_of(a.why.is_(None)) == 0,
                number_of(a.why == WhyRejected.EXPERT_ANSWERED.value) == 0,
            )
        )

    # --- the dataset ---------------------------------------------------------------

    def kept(self, run_id: str) -> Iterator[AnswerRow]:
        """In the order of the prompts, without loading all of them. Includes the answers that a
        check of an earlier draft has left out, because the new draft is checked again."""
        after = (-1, -1)
        a = AnswerRow
        while True:
            query = (
                sa.select(a)
                .where(
                    a.run_id == run_id,
                    sa.or_(a.why.is_(None), a.why == WhyRejected.NOT_SUPPORTED.value),
                    sa.tuple_(a.place, a.sample) > sa.tuple_(*map(sa.literal, after)),
                )
                .order_by(a.place, a.sample)
                .limit(_AT_ONCE)
            )
            with db.read_session() as session:
                rows = list(session.scalars(query))
            yield from rows
            if len(rows) < _AT_ONCE:
                return
            after = (rows[-1].place, rows[-1].sample)

    def kept_places(self, run_id: str) -> list[int]:
        """The prompts of the rows that `kept` yields, in order."""
        a = AnswerRow
        query = (
            sa.select(a.place)
            .where(
                a.run_id == run_id,
                sa.or_(a.why.is_(None), a.why == WhyRejected.NOT_SUPPORTED.value),
            )
            .distinct()
            .order_by(a.place)
        )
        with db.read_session() as session:
            return list(session.scalars(query))

    def positions(self, run_id: str) -> list[tuple[int, int, str | None]]:
        """The key, the position in the draft and the reason of every answer that went into it."""
        a = AnswerRow
        query = sa.select(a.key, a.position, a.why).where(
            a.run_id == run_id, a.position.is_not(None)
        )
        with db.read_session() as session:
            return [
                (key, position, why)
                for key, position, why in session.execute(query)
                if position is not None
            ]

    def change(self, changes: Sequence[Mapping[str, Any]]) -> None:
        """Each change has the `key` of an answer and its new values."""
        with db.session() as session:
            for part in batched(changes, _AT_ONCE):
                session.execute(sa.update(AnswerRow), list(part))
