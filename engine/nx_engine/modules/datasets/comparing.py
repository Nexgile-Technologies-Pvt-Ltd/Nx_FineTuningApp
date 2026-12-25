"""Ask a judge whether two answers contradict each other (DAT-6).

It gets two kinds of pairs. The rows of the first kind ask the same, and the rules in `alike.py`
could not say more than that their answers differ, or they found different numbers. The rows of
the second kind have many words of their questions in common, so they may ask the same.

What a judge says is kept for the two texts, so nothing is asked twice, also not in a later version.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.datasets import DatasetsError
from nx_engine.contracts.llm import CallContext, GenerateRequest, GenerateResult, ResultStatus
from nx_engine.core.types import ContractModel
from nx_engine.modules.datasets import alike, prompts, store
from nx_engine.modules.datasets.alike import Relation
from nx_engine.modules.datasets.copies import COPY, GroupKind, answer_of, question_of
from nx_engine.modules.datasets.models import (
    AnswerMarkRecord,
    ComparedRecord,
    DatasetRecord,
    GroupRecord,
    GroupRowRecord,
    MemberRecord,
    RowRecord,
    VersionRecord,
)
from nx_engine.modules.datasets.review import scope_of
from nx_engine.modules.datasets.runs import Job, Outcome, Run, RunKind, Step, words_for

if TYPE_CHECKING:
    from nx_engine.contracts.datasets import DatasetRow
    from nx_engine.modules.datasets.service import DatasetsService

# Above this many rows, only the rows of a group are compared (proposed). The search for questions
# in other words would take too long.
MOST_ROWS = 20_000
_TOKENS = 300
_GONE = "One of the rows is not in this version any more."


class CompareSettings(ContractModel):
    model_id: str = Field(min_length=1, max_length=300)
    alike: bool = Field(
        default=True,
        description="Also compare rows whose questions only have many words in common",
    )


class NothingToCompareError(DatasetsError):
    code = "datasets.nothing_to_compare"


@dataclass(frozen=True, slots=True, kw_only=True)
class ToCompare:
    # Pairs of answers to the same question.
    in_groups: int
    # Pairs of rows whose questions have many words in common.
    alike: int
    # False when there are too many rows to look for questions in other words.
    complete: bool


@dataclass(frozen=True, slots=True)
class _Text:
    question: str
    answer: str
    content: bytes


class Comparing:
    """The task that compares answers. See `runs.Task`."""

    # Its answers decide what a model learns, so it needs the same permission as a teacher.
    purpose = Purpose.JUDGE_SHAPING
    prompt_version = prompts.COMPARE_VERSION

    def __init__(self, datasets: DatasetsService) -> None:
        self._datasets = datasets

    def to_compare(self, version_id: str) -> ToCompare:
        """How many pairs a judge could compare now."""
        in_groups, close, complete = self._pairs(version_id)
        return ToCompare(in_groups=len(in_groups), alike=len(close), complete=complete)

    def start(self, version_id: str, settings: CompareSettings) -> Run:
        version = self._datasets.draft(version_id)
        self._datasets.require_allowed(
            settings.model_id, self.purpose, version.project_id, version.line_id
        )
        self._datasets.copies.check(version_id)
        in_groups, close, _ = self._pairs(version_id)
        pairs = [*in_groups, *(close if settings.alike else [])]
        if not pairs:
            raise NothingToCompareError(
                "There are no answers to compare.",
                next_step="All answers to the same question were compared already.",
            )
        return self._datasets.runs.start(
            version_id,
            RunKind.COMPARE,
            settings.model_dump(mode="json"),
            ["\n".join(pair) for pair in pairs],
        )

    def _pairs(self, version_id: str) -> tuple[list[tuple[str, str]], list[tuple[str, str]], bool]:
        """Pairs of rows by ID: those in one group, and those with questions that look alike."""
        g, w = GroupRecord, GroupRowRecord
        with self._datasets.reading() as session:
            version, dataset = self._datasets.find(session, version_id)
            known = set(
                session.scalars(
                    select(ComparedRecord.pair).where(ComparedRecord.scope == scope_of(dataset))
                )
            )
            rows = self._rows(session, version)
            by_key = {key: (row, content) for key, row, content in rows}
            answers: dict[str, dict[int, int]] = {}
            groups: dict[int, set[str]] = {}
            for name, kind, answer, row_key in session.execute(
                select(w.name, g.kind, w.answer, w.row_key)
                .join(g, (g.version_key == w.version_key) & (g.name == w.name))
                .where(w.version_key == version.key)
                .order_by(g.number, w.answer, w.row_key)
            ):
                groups.setdefault(row_key, set()).add(name)
                if kind != GroupKind.COPIES and row_key in by_key:
                    answers.setdefault(name, {}).setdefault(answer, row_key)
            in_groups = []
            for some in answers.values():
                keys = list(some.values())
                for i, first in enumerate(keys):
                    for second in keys[i + 1 :]:
                        (a, a_key), (b, b_key) = by_key[first], by_key[second]
                        if alike.pair_key(a_key, b_key) not in known:
                            in_groups.append((a.row_id, b.row_id))
            close = []
            complete = len(rows) <= MOST_ROWS
            if complete:
                seen: set[bytes] = set()
                for i, j, _ in alike.close_questions([question_of(row) for _, row, _ in rows]):
                    (one, a, a_key), (two, b, b_key) = rows[i], rows[j]
                    pair = alike.pair_key(a_key, b_key)
                    if (
                        a_key == b_key
                        or pair in known
                        or pair in seen
                        or groups.get(one, set()) & groups.get(two, set())
                    ):
                        continue
                    seen.add(pair)
                    close.append((a.row_id, b.row_id))
        return in_groups, close, complete

    def _rows(
        self, session: Session, version: VersionRecord
    ) -> list[tuple[int, DatasetRow, bytes]]:
        """The rows that take part, with their key and the mark of their text."""
        m, a = MemberRecord, AnswerMarkRecord
        hidden = self._datasets.hidden_rows()
        found = session.execute(
            store.member_query()
            .add_columns(a.content)
            .join(a, a.rev == m.rev)
            .where(m.version_key == version.key, a.content.is_not(None), m.left_out.is_(None))
            .order_by(m.position)
            .limit(MOST_ROWS + 1)
        ).all()
        return [
            (place.row_key, row, place.content)
            for place, row in zip(found, store.load(session, found), strict=True)
            if row.row_id not in hidden
        ]

    # The run

    def _texts(self, session: Session, job: Job, step: Step) -> tuple[_Text, _Text] | None:
        """The two rows of a step, or None when one is not in the version any more."""
        m, a = MemberRecord, AnswerMarkRecord
        out = []
        for row_id in step.target.split("\n"):
            found = session.execute(
                store.member_query()
                .add_columns(a.content)
                .join(a, a.rev == m.rev)
                .where(m.version_key == job.version_key, RowRecord.row_id == row_id)
            ).one_or_none()
            if found is None or found.content is None or found.left_out not in (None, COPY):
                return None
            row = store.load(session, [found])[0]
            out.append(_Text(question_of(row), answer_of(row), found.content))
        return out[0], out[1]

    def ask(self, job: Job, steps: Sequence[Step]) -> Sequence[GenerateRequest | Outcome]:
        out: list[GenerateRequest | Outcome] = []
        context = CallContext(
            project_id=job.project_id,
            line_id=job.line_id,
            job_id=job.run_id,
            prompt_version=self.prompt_version,
        )
        with self._datasets.reading() as session:
            for step in steps:
                texts = self._texts(session, job, step)
                if texts is None:
                    out.append(Outcome(failure=_GONE))
                    continue
                first, second = texts
                out.append(
                    GenerateRequest(
                        model_id=job.model_id,
                        messages=prompts.compare_messages(
                            (first.question, first.answer), (second.question, second.answer)
                        ),
                        response_schema=prompts.compare_schema(),
                        max_output_tokens=_TOKENS,
                        context=context,
                    )
                )
        return out

    def save(self, session: Session, job: Job, step: Step, result: GenerateResult) -> Outcome:
        if result.status is not ResultStatus.COMPLETE:
            return Outcome(failure=words_for(result))
        relation, reason = Relation(result.data["relation"]), str(result.data["reason"]).strip()
        texts = self._texts(session, job, step)
        if texts is None:
            return Outcome(failure=_GONE)
        first, second = texts
        scope = scope_of(self._dataset(session, job))
        pair = alike.pair_key(first.content, second.content)
        session.execute(
            delete(ComparedRecord).where(ComparedRecord.scope == scope, ComparedRecord.pair == pair)
        )
        session.add(
            ComparedRecord(
                scope=scope,
                pair=pair,
                first=first.content,
                second=second.content,
                relation=relation.value,
                reason=reason[:1000],
                judge=result.provenance.model_id,
                prompt_version=self.prompt_version,
                compared_at=self._datasets.now(),
            )
        )
        self._datasets.copies.count_up(session, scope)
        return Outcome(made=int(relation is Relation.CONTRADICTION))

    @staticmethod
    def _dataset(session: Session, job: Job) -> DatasetRecord:
        version = session.get_one(VersionRecord, job.version_key)
        return session.get_one(DatasetRecord, version.dataset_id)

    def fail(self, job: Job, step: Step, words: str) -> Outcome:
        return Outcome(failure=words)

    def finish(self, job: Job) -> None:
        self._datasets.copies.check(job.version_id)
