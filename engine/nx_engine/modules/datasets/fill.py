"""Write rows that the documents alone do not give (DAT-4, DAT-5).

* `MadeUp` writes made-up pairs for the categories that miss their goal, each from a real
  passage. They stay marked as made up for good.
* `Unanswered` writes questions close to a passage whose answer should be in no document.
  `support.py` then looks for the answer in all documents, before the row can be used.

Both take passages of the training side only: rows from the others would be test data.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from itertools import batched
from typing import TYPE_CHECKING, Any

from pydantic import Field
from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.curation import Chunk, ChunkNotFoundError
from nx_engine.contracts.datasets import (
    DatasetsError,
    Message,
    NewRow,
    RowKind,
    RowOrigin,
    RowPurpose,
)
from nx_engine.contracts.llm import CallContext, GenerateRequest, GenerateResult, ResultStatus
from nx_engine.core.types import ContractModel
from nx_engine.modules.datasets import prompts, similar, store
from nx_engine.modules.datasets.codec import decode, mended, questions
from nx_engine.modules.datasets.estimate import ask_now, count_up, spread
from nx_engine.modules.datasets.mix import CategoryMix, CategoryState, MixSettings, room
from nx_engine.modules.datasets.models import (
    MemberRecord,
    PassageRow,
    RowPassage,
    RowRecord,
    SearchRecord,
    TextKeyRecord,
    VersionRecord,
)
from nx_engine.modules.datasets.pairs import TOKENS_PER_PAIR, Preview, PreviewPassage
from nx_engine.modules.datasets.runs import WORDS, Job, Outcome, Run, RunKind, Step, words_for
from nx_engine.modules.datasets.sources_of import citation_of, documents_of, teacher_of

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService

# So many made-up rows can come from one passage. More would only say the same again (proposed).
MOST_PER_PASSAGE = 10
# So many are asked for in one call (proposed).
PER_CALL = 5
# Questions without an answer for each passage (proposed).
UNANSWERED_PER_PASSAGE = 2
# So many questions that are there already go into a prompt.
_SHOWN = 20


class MadeUpSettings(ContractModel):
    model_id: str = Field(min_length=1, max_length=300)
    categories: tuple[str, ...] = Field(
        default=(),
        max_length=1000,
        description="Categories to fill, by name. Empty: all that miss their goal",
    )


class UnansweredSettings(ContractModel):
    model_id: str = Field(min_length=1, max_length=300)
    count: int = Field(default=20, ge=1, le=100_000, description="Questions to write, at most")
    categories: tuple[str, ...] = Field(
        default=(), max_length=1000, description="Only close to these categories. Empty: all"
    )


class NothingToFillError(DatasetsError):
    code = "datasets.nothing_to_fill"


@dataclass(frozen=True, slots=True, kw_only=True)
class Target:
    """What one call is asked for."""

    chunk_id: str
    count: int
    # How often the passage was asked for in this run before.
    round: int = 0

    def to_text(self) -> str:
        return f"{self.chunk_id}\n{self.count}\n{self.round}"

    @classmethod
    def from_text(cls, text: str) -> Target:
        chunk_id, count, turn = text.rsplit("\n", 2)
        return cls(chunk_id=chunk_id, count=int(count), round=int(turn))


@dataclass(frozen=True, slots=True, kw_only=True)
class _Chosen:
    targets: list[Target]
    chunks: dict[str, Chunk]
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Written:
    row: NewRow
    # Only for a question without an answer: what a document with the answer would say.
    words: tuple[str, ...] = ()


def share_out(wanted: int, free: Sequence[tuple[str, int]], per_call: int) -> list[Target]:
    """Divide `wanted` rows over passages, each with the number of rows that it can still give.

    Every passage gets its turn before one is asked again, so that the rows come from all over
    the documents.
    """
    targets: list[Target] = []
    left = dict(free)
    turn = 0
    while wanted > 0 and (open_ones := [name for name, number in left.items() if number > 0]):
        for index, name in enumerate(open_ones):
            fair = -(-wanted // (len(open_ones) - index))
            count = min(fair, per_call, left[name], wanted)
            if count <= 0:
                break
            targets.append(Target(chunk_id=name, count=count, round=turn))
            left[name] -= count
            wanted -= count
        turn += 1
    return targets


class _FromPassages:
    """What both tasks have in common. See `runs.Task`."""

    kind: RunKind
    purpose = Purpose.TEACHER
    prompt_version: str

    def __init__(self, datasets: DatasetsService) -> None:
        self._datasets = datasets

    # Each task says these

    def _choose(self, session: Session, version: VersionRecord, project_id: str, s: Any) -> _Chosen:
        raise NotImplementedError

    def _request(
        self, chunk: Chunk, target: Target, model_id: str, asked: Sequence[str], c: CallContext
    ) -> GenerateRequest:
        raise NotImplementedError

    def _read(self, chunk: Chunk, target: Target, result: GenerateResult, mix: MixSettings) -> Any:
        raise NotImplementedError

    def _room(self, session: Session, version_key: int, chunk: Chunk, mix: MixSettings) -> int:
        raise NotImplementedError

    # What the screens call

    def start(self, version_id: str, settings: Any) -> Run:
        version = self._datasets.draft(version_id)
        self._datasets.require_allowed(
            settings.model_id, self.purpose, version.project_id, version.line_id
        )
        with self._datasets.reading() as session:
            found, dataset = self._datasets.find_draft(session, version_id)
            chosen = self._choose(session, found, dataset.project_id, settings)
        return self._datasets.runs.start(
            version_id,
            self.kind,
            settings.model_dump(mode="json"),
            [target.to_text() for target in chosen.targets],
        )

    def preview(self, version_id: str, settings: Any) -> Preview:
        """Write rows for a few passages and save nothing."""
        version = self._datasets.draft(version_id)
        decision = self._datasets.require_allowed(
            settings.model_id, self.purpose, version.project_id, version.line_id
        )
        with self._datasets.reading() as session:
            found, dataset = self._datasets.find_draft(session, version_id)
            chosen = self._choose(session, found, dataset.project_id, settings)
            mix = self._datasets.mixes.plan(session, found).settings
            sample = spread(chosen.targets)
            asked = self._asked(session, found.key, [t.chunk_id for t in sample])
        context = self._context(version.project_id, version.line_id)
        chunks = [chosen.chunks[target.chunk_id] for target in sample]
        answers = ask_now(
            self._datasets.llm(),
            self,
            [
                self._request(chunk, target, settings.model_id, asked[chunk.id], context)
                for chunk, target in zip(chunks, sample, strict=True)
            ],
        )
        passages = []
        for chunk, target, answer in zip(chunks, sample, answers, strict=True):
            rows, failure = self._rows(chunk, target, answer, mix)
            passages.append(
                PreviewPassage(chunk=chunk, pairs=tuple(w.row for w in rows), failure=failure)
            )
        return Preview(
            passages=tuple(passages),
            estimate=count_up(
                answers, rows=sum(len(p.pairs) for p in passages), steps=len(chosen.targets)
            ),
            warnings=(*chosen.warnings, *decision.warnings),
        )

    # The task

    def _context(
        self, project_id: str, line_id: str | None, job_id: str | None = None
    ) -> CallContext:
        return CallContext(
            project_id=project_id,
            line_id=line_id,
            job_id=job_id,
            prompt_version=self.prompt_version,
        )

    def ask(self, job: Job, steps: Sequence[Step]) -> list[GenerateRequest | Outcome]:
        targets = [Target.from_text(step.target) for step in steps]
        with self._datasets.reading() as session:
            asked = self._asked(session, job.version_key, [t.chunk_id for t in targets])
        context = self._context(job.project_id, job.line_id, job.run_id)
        out: list[GenerateRequest | Outcome] = []
        for target in targets:
            try:
                chunk = self._datasets.curation.get_chunk(target.chunk_id)
            except ChunkNotFoundError:
                out.append(Outcome(failure="The passage is not there any more."))
                continue
            out.append(self._request(chunk, target, job.model_id, asked[chunk.id], context))
        return out

    def save(self, session: Session, job: Job, step: Step, result: GenerateResult) -> Outcome:
        target = Target.from_text(step.target)
        chunk = self._datasets.curation.get_chunk(target.chunk_id)
        version, _ = self._datasets.find(session, job.version_id)
        mix = self._datasets.mixes.plan(session, version).settings
        rows, failure = self._rows(chunk, target, result, mix)
        new = {_key(row) for row in new_ones(session, job.version_key, [w.row for w in rows])}
        rows = [w for w in rows if _key(w.row) in new]
        rows = rows[: max(0, self._room(session, job.version_key, chunk, mix))]
        if rows:
            written = self._datasets.append(session, job.version_key, [w.row for w in rows])
            searches = [
                {
                    "rev": rev,
                    "words": json.dumps(list(w.words), ensure_ascii=False),
                    "passages": 0,
                    "documents": 0,
                    "closest": "[]",
                }
                for (rev, row), w in zip(written, rows, strict=True)
                if row.purpose is RowPurpose.NOT_IN_DOCUMENTS
            ]
            if searches:
                session.execute(insert(SearchRecord), searches)
        return Outcome(made=len(rows), failure=failure)

    def fail(self, job: Job, step: Step, words: str) -> Outcome:
        return Outcome(failure=words)

    def finish(self, job: Job) -> None:
        self._datasets.after_change(job.version_id)

    def _rows(
        self, chunk: Chunk, target: Target, result: GenerateResult, mix: MixSettings
    ) -> tuple[list[_Written], str | None]:
        """The rows in an answer. An empty list is a good answer for a thin passage."""
        if result.status is not ResultStatus.COMPLETE:
            return [], words_for(result)
        found: list[_Written] = self._read(chunk, target, result, mix)
        kept: dict[bytes, _Written] = {}
        for written in found:
            kept.setdefault(_key(written.row), written)
        said = next(iter(result.data.values()))
        if said and not found:
            return [], WORDS[ResultStatus.INVALID]
        return list(kept.values())[: target.count], None

    def _blank(self, chunk: Chunk, result: GenerateResult) -> NewRow:
        documents = documents_of(self._datasets.sources, [chunk.document_id])
        return NewRow(
            kind=RowKind.CHAT,
            messages=(),
            origin=RowOrigin.TEACHER,
            category=chunk.category_name,
            citations=(citation_of(chunk, documents.get(chunk.document_id)),),
            teacher=teacher_of(result.provenance),
        )

    def _asked(
        self, session: Session, version_key: int, chunk_ids: Iterable[str]
    ) -> dict[str, list[str]]:
        """The questions that rows of the version already ask about each passage.

        A row that became a blind test case is left out, because a teacher must not see it.
        """
        found: dict[str, list[str]] = defaultdict(list)
        hidden = self._datasets.hidden_rows()
        for part in batched(sorted(set(chunk_ids)), store.BATCH):
            for chunk_id, row_id, messages in session.execute(
                select(PassageRow.chunk_id, RowRecord.row_id, RowRecord.messages)
                .join(RowPassage, RowPassage.passage_key == PassageRow.key)
                .join(RowRecord, RowRecord.rev == RowPassage.rev)
                .join(MemberRecord, MemberRecord.rev == RowPassage.rev)
                .where(MemberRecord.version_key == version_key, PassageRow.chunk_id.in_(part))
                .order_by(MemberRecord.position.desc())
            ):
                if row_id not in hidden and len(found[chunk_id]) < _SHOWN:
                    found[chunk_id] += questions(decode(messages))[-1:]
        return found


def new_ones(session: Session, version_key: int, rows: Sequence[NewRow]) -> list[NewRow]:
    """Leave out questions that a row of the version asks already, word for word."""
    keys = {_key(row) for row in rows}
    there = set(
        session.scalars(
            select(TextKeyRecord.key)
            .join(MemberRecord, MemberRecord.rev == TextKeyRecord.rev)
            .where(MemberRecord.version_key == version_key, TextKeyRecord.key.in_(keys))
        )
    )
    return [row for row in rows if _key(row) not in there]


def _key(row: NewRow) -> bytes:
    return similar.text_key(row.messages[0].content or "")


def _turns(question: str, answer: str) -> tuple[Message, ...]:
    return (Message(role="user", content=question), Message(role="assistant", content=answer))


def _names(names: Sequence[str | None]) -> str:
    shown = [f"“{name}”" for name in names[:5]]
    if len(names) > 5:
        shown.append(f"{len(names) - 5} more")
    return ", ".join(shown)


class MadeUp(_FromPassages):
    """The task that writes made-up pairs for thin categories (DAT-4)."""

    kind = RunKind.MADE_UP
    prompt_version = prompts.MADE_UP_VERSION

    def _choose(
        self, session: Session, version: VersionRecord, project_id: str, s: MadeUpSettings
    ) -> _Chosen:
        mixes = self._datasets.mixes
        mix = mixes.plan(session, version).settings
        wanted = set(s.categories)
        found = [
            category
            for category in mixes.categories(session, version, project_id, mix)
            if category.missing and (not wanted or category.name in wanted)
        ]
        empty = [c.name for c in found if c.state is CategoryState.NO_DOCUMENTS]
        elsewhere = [c.name for c in found if c.state is CategoryState.NO_TRAINING_DOCUMENTS]
        short = {c.name: c for c in found if c.state is CategoryState.SHORT}
        warnings = []
        if empty:
            warnings.append(f"{_names(empty)}: there is no document, so nothing is made up.")
        if elsewhere:
            warnings.append(
                f"{_names(elsewhere)}: all documents are on the validation or the test side, so "
                "nothing is made up."
            )
        if not short:
            raise NothingToFillError(
                " ".join(warnings) or "No category misses its goal.",
                next_step="Add documents for them, and cut them into passages."
                if warnings
                else "Raise a goal on “Categories” first, when you want more rows.",
            )
        made = self._made_up(session, version.key)
        _, not_training = mixes.documents(session, version.key)
        free: dict[str | None, list[tuple[str, int]]] = defaultdict(list)
        chunks = {}
        for chunk in self._datasets.pairs.passages(project_id):
            if chunk.category_name in short and not mixes.is_elsewhere(chunk, not_training):
                chunks[chunk.id] = chunk
                left = MOST_PER_PASSAGE - made[chunk.id]
                free[chunk.category_name].append((chunk.id, left))
        targets = []
        for name, category in short.items():
            targets += share_out(category.missing, free[name], PER_CALL)
            most = sum(max(0, left) for _, left in free[name])
            if most < category.missing:
                warnings.append(self._too_few(category, most))
        if not targets:
            raise NothingToFillError(
                " ".join(warnings), next_step="Add documents, or lower the goal."
            )
        # First one call for each passage, then the second ones, so that a later call can see
        # what the earlier ones gave.
        targets.sort(key=lambda t: t.round)
        return _Chosen(targets=targets, chunks=chunks, warnings=tuple(warnings))

    @staticmethod
    def _too_few(category: CategoryMix, most: int) -> str:
        passages = category.training_passages
        return (
            f"“{category.name}” misses {category.missing:,} rows, and its "
            f"{'passage' if passages == 1 else f'{passages:,} passages'} can give {most:,} more at "
            f"most, {MOST_PER_PASSAGE} each. Add documents for the rest."
        )

    @staticmethod
    def _made_up(session: Session, version_key: int) -> Counter[str]:
        """How many made-up rows came from each passage. Those that were left out count too."""
        return Counter(
            session.scalars(
                select(PassageRow.chunk_id)
                .join(RowPassage, RowPassage.passage_key == PassageRow.key)
                .join(RowRecord, RowRecord.rev == RowPassage.rev)
                .join(MemberRecord, MemberRecord.rev == RowPassage.rev)
                .where(MemberRecord.version_key == version_key, RowRecord.synthetic.is_(True))
            ).all()
        )

    def _request(
        self, chunk: Chunk, target: Target, model_id: str, asked: Sequence[str], c: CallContext
    ) -> GenerateRequest:
        return GenerateRequest(
            model_id=model_id,
            messages=prompts.made_up_messages(chunk, target.count, asked),
            context=c,
            max_output_tokens=TOKENS_PER_PAIR * target.count,
            response_schema=prompts.made_up_schema(),
        )

    def _read(
        self, chunk: Chunk, target: Target, result: GenerateResult, mix: MixSettings
    ) -> list[_Written]:
        blank = replace(self._blank(chunk, result), synthetic=True)
        found = [(p["question"].strip(), p["answer"].strip()) for p in mended(result.data["pairs"])]
        return [_Written(replace(blank, messages=_turns(q, a))) for q, a in found if q and a]

    def _room(self, session: Session, version_key: int, chunk: Chunk, mix: MixSettings) -> int:
        there = self._datasets.mixes.answers_in(session, version_key, chunk.category_name)
        return mix.goal_of(chunk.category_name) - there


class Unanswered(_FromPassages):
    """The task that writes questions whose answer should be in no document (DAT-5)."""

    kind = RunKind.UNANSWERED
    prompt_version = prompts.UNANSWERED_VERSION

    def _choose(
        self, session: Session, version: VersionRecord, project_id: str, s: UnansweredSettings
    ) -> _Chosen:
        mixes = self._datasets.mixes
        mix = mixes.plan(session, version).settings
        most = self._left(session, version.key, mix)
        if most <= 0:
            counts = mixes.counts(session, version.key)
            raise NothingToFillError(
                f"This version has {counts.unanswered:,} questions without an answer in the "
                f"documents, and the limit is {mix.most_unanswered}% of the rows.",
                next_step="Write other rows first, or raise the limit on “Categories”.",
            )
        _, not_training = mixes.documents(session, version.key)
        chunks = {
            chunk.id: chunk
            for chunk in self._datasets.pairs.passages(project_id)
            if (not s.categories or chunk.category_name in s.categories)
            and not mixes.is_elsewhere(chunk, not_training)
        }
        if not chunks:
            raise NothingToFillError(
                "There is no passage on the training side to write questions for.",
                next_step="Add documents and cut them into passages, or choose other categories.",
            )
        warnings = []
        if s.count > most:
            warnings.append(
                f"Only {most:,} questions are written, because at most {mix.most_unanswered}% of "
                "the rows may have no answer in the documents."
            )
        count = min(s.count, most)
        # From all over the documents.
        needed = min(len(chunks), -(-count // UNANSWERED_PER_PASSAGE))
        names = list(chunks)
        chosen = [names[index * len(names) // needed] for index in range(needed)]
        targets = share_out(
            count, [(name, MOST_PER_PASSAGE) for name in chosen], UNANSWERED_PER_PASSAGE
        )
        return _Chosen(targets=targets, chunks=chunks, warnings=tuple(warnings))

    def _left(self, session: Session, version_key: int, mix: MixSettings) -> int:
        counts = self._datasets.mixes.counts(session, version_key)
        return room(counts.rows - counts.unanswered, mix.most_unanswered) - counts.unanswered

    def _request(
        self, chunk: Chunk, target: Target, model_id: str, asked: Sequence[str], c: CallContext
    ) -> GenerateRequest:
        return GenerateRequest(
            model_id=model_id,
            messages=prompts.unanswered_messages(chunk, target.count, asked),
            context=c,
            max_output_tokens=TOKENS_PER_PAIR * target.count,
            response_schema=prompts.unanswered_schema(),
        )

    def _read(
        self, chunk: Chunk, target: Target, result: GenerateResult, mix: MixSettings
    ) -> list[_Written]:
        blank = replace(self._blank(chunk, result), purpose=RowPurpose.NOT_IN_DOCUMENTS)
        out = []
        for item in mended(result.data["questions"]):
            question = item["question"].strip()
            if question:
                words = tuple(word.strip() for word in item["words"] if word.strip())
                messages = _turns(question, wording(mix.wordings, chunk.language, question))
                out.append(_Written(replace(blank, messages=messages), words[:20]))
        return out

    def _room(self, session: Session, version_key: int, chunk: Chunk, mix: MixSettings) -> int:
        return self._left(session, version_key, mix)


def wording(chosen: Sequence[str], language: str | None, question: str) -> str:
    """How the model says that something is not in the documents.

    With several wordings, the question decides which one, so that the same question always gets
    the same answer.
    """
    if chosen:
        return chosen[similar.text_key(question)[0] % len(chosen)]
    known = prompts.NOT_IN_DOCUMENTS
    return known.get((language or "en").split("-")[0].lower(), known["en"])
