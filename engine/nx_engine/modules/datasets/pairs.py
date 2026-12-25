"""Write question and answer pairs from passages with a teacher model (DAT-1, DAT-11).

Every pair cites the passage it was made from, and names the teacher, its terms and the
version of the prompt. The licence gate is asked before a run starts, and by the `llm`
module again before each call.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.curation import (
    MAX_PAGE_SIZE,
    Chunk,
    ChunkFilter,
    ChunkFlag,
    ChunkNotFoundError,
)
from nx_engine.contracts.datasets import (
    DatasetsError,
    Message,
    NewRow,
    RowKind,
    RowOrigin,
    VersionNotFoundError,
)
from nx_engine.contracts.llm import (
    CallContext,
    GenerateRequest,
    GenerateResult,
    ResultStatus,
)
from nx_engine.core.types import ContractModel
from nx_engine.modules.datasets import prompts, similar
from nx_engine.modules.datasets.estimate import Estimate, ask_now, count_up, spread
from nx_engine.modules.datasets.models import MemberRecord, PassageRow, RowPassage
from nx_engine.modules.datasets.prompts import QuestionKind
from nx_engine.modules.datasets.runs import WORDS, Job, Outcome, Run, RunKind, Step, words_for
from nx_engine.modules.datasets.sources_of import citation_of, documents_of, teacher_of

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService

# Room for one question, its answer and the JSON around them (proposed).
TOKENS_PER_PAIR = 400


class PairSettings(ContractModel):
    """What the user chooses before a run."""

    model_id: str = Field(min_length=1, max_length=300)
    kinds: tuple[QuestionKind, ...] = Field(default=tuple(QuestionKind), min_length=1)
    per_passage: int = Field(
        default=3, ge=1, le=10, description="At most this many pairs (3 is proposed)"
    )
    category_ids: tuple[str, ...] = Field(default=(), max_length=500)
    document_ids: tuple[str, ...] = Field(default=(), max_length=5000)
    skip_used: bool = Field(
        default=True, description="Leave out passages that already have a row in this draft"
    )


class NoPassagesError(DatasetsError):
    code = "datasets.no_passages"


class NoEarlierRunError(DatasetsError):
    code = "datasets.no_earlier_run"


@dataclass(frozen=True, slots=True, kw_only=True)
class PreviewPassage:
    chunk: Chunk
    pairs: tuple[NewRow, ...]
    # Why there are no pairs, when something went wrong.
    failure: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Preview:
    """What a few passages gave, and what that means for all of them."""

    passages: tuple[PreviewPassage, ...]
    estimate: Estimate
    warnings: tuple[str, ...]


@dataclass(slots=True, kw_only=True)
class PassageGroup:
    """The passages of one category."""

    category_id: str | None
    name: str | None
    passages: int = 0
    # Without a row in the version.
    without_rows: int = 0


class Pairs:
    """The task that writes pairs. See `runs.Task`."""

    purpose = Purpose.TEACHER
    prompt_version = prompts.PAIRS_VERSION

    def __init__(self, datasets: DatasetsService) -> None:
        self._datasets = datasets

    # What the screens call

    def start(self, version_id: str, settings: PairSettings) -> Run:
        """Write pairs for every chosen passage, in the background."""
        version = self._datasets.draft(version_id)
        self._datasets.require_allowed(
            settings.model_id, self.purpose, version.project_id, version.line_id
        )
        targets = [chunk.id for chunk in self._chosen(version_id, version.project_id, settings)]
        if not targets:
            raise self._nothing(settings)
        return self._datasets.runs.start(
            version_id, RunKind.PAIRS, settings.model_dump(mode="json"), targets
        )

    def start_like(self, version_id: str, chunk_ids: Sequence[str], like_version_id: str) -> Run:
        """Write pairs for exactly these passages, as the last run of another version did."""
        version = self._datasets.draft(version_id)
        settings = self._last_settings(like_version_id)
        self._datasets.require_allowed(
            settings.model_id, self.purpose, version.project_id, version.line_id
        )
        targets = [it for it in dict.fromkeys(chunk_ids) if self._usable(it, version.project_id)]
        if not targets:
            raise NoPassagesError(
                "None of these passages can be used for pairs.",
                next_step="Cut the documents into passages again, then choose from the new ones.",
            )
        return self._datasets.runs.start(
            version_id, RunKind.PAIRS, settings.model_dump(mode="json"), targets
        )

    def _last_settings(self, version_id: str) -> PairSettings:
        """The choices of the last run, without its choice of passages."""
        version = self._datasets.get_version(version_id)
        with suppress(VersionNotFoundError):  # An earlier version can be deleted.
            while True:
                for run in self._datasets.runs.of_version(version.id):
                    if run.kind is RunKind.PAIRS:
                        everywhere = {"category_ids": (), "document_ids": (), "skip_used": False}
                        return PairSettings.model_validate(run.settings | everywhere)
                if version.parent_version_id is None:
                    break
                version = self._datasets.get_version(version.parent_version_id)
        raise NoEarlierRunError(
            "No model has written questions and answers for this dataset yet.",
            next_step="Open the draft, choose a teacher under “Make rows”, and write the rows there.",
        )

    def _usable(self, chunk_id: str, project_id: str) -> bool:
        try:
            chunk = self._datasets.curation.get_chunk(chunk_id)
        except ChunkNotFoundError:
            return False
        return chunk.project_id == project_id and ChunkFlag.REDACTION_HARMS_TEXT not in chunk.flags

    def groups(self, version_id: str) -> list[PassageGroup]:
        """The passages of the project by category, those without a category last."""
        version = self._datasets.get_version(version_id)
        used = self._used(version_id)
        groups: dict[str | None, PassageGroup] = {}
        for chunk in self.passages(version.project_id):
            group = groups.setdefault(
                chunk.category_id,
                PassageGroup(category_id=chunk.category_id, name=chunk.category_name),
            )
            group.passages += 1
            group.without_rows += chunk.id not in used
        return sorted(groups.values(), key=lambda g: (g.category_id is None, g.name or ""))

    def preview(self, version_id: str, settings: PairSettings) -> Preview:
        """Write pairs for a few passages and save nothing."""
        version = self._datasets.draft(version_id)
        decision = self._datasets.require_allowed(
            settings.model_id, self.purpose, version.project_id, version.line_id
        )
        chunks = list(self._chosen(version_id, version.project_id, settings))
        if not chunks:
            raise self._nothing(settings)
        sample = spread(chunks)
        context = CallContext(
            project_id=version.project_id,
            line_id=version.line_id,
            prompt_version=self.prompt_version,
        )
        answers = ask_now(
            self._datasets.llm(),
            self,
            [self._request(chunk, settings, context) for chunk in sample],
        )
        documents = documents_of(self._datasets.sources, [c.document_id for c in sample])
        passages = []
        for chunk, answer in zip(sample, answers, strict=True):
            rows, failure = self._read(chunk, documents, answer, settings)
            passages.append(PreviewPassage(chunk=chunk, pairs=tuple(rows), failure=failure))
        return Preview(
            passages=tuple(passages),
            estimate=count_up(answers, rows=sum(len(p.pairs) for p in passages), steps=len(chunks)),
            warnings=decision.warnings,
        )

    @staticmethod
    def _nothing(settings: PairSettings) -> NoPassagesError:
        chosen = settings.category_ids or settings.document_ids
        return NoPassagesError(
            "There is no passage to write pairs from.",
            next_step="Choose other categories or documents, or allow passages that already have "
            "rows."
            if chosen or settings.skip_used
            else "Add documents and cut them into passages first.",
        )

    def _chosen(self, version_id: str, project_id: str, settings: PairSettings) -> Iterator[Chunk]:
        """The passages of the project that the settings ask for."""
        used = self._used(version_id) if settings.skip_used else frozenset()
        found = self.passages(project_id, settings.category_ids, settings.document_ids)
        return (chunk for chunk in found if chunk.id not in used)

    def passages(
        self,
        project_id: str,
        category_ids: tuple[str, ...] = (),
        document_ids: tuple[str, ...] = (),
    ) -> Iterator[Chunk]:
        """Every passage of the project that rows can be made from."""
        cursor = None
        while True:
            page = self._datasets.curation.list_chunks(
                ChunkFilter(
                    project_id=project_id,
                    category_ids=category_ids,
                    document_ids=document_ids,
                    without_flags=(ChunkFlag.REDACTION_HARMS_TEXT,),
                    cursor=cursor,
                    limit=MAX_PAGE_SIZE,
                )
            )
            yield from page.items
            cursor = page.next_cursor
            if cursor is None:
                return

    def _used(self, version_id: str) -> frozenset[str]:
        with self._datasets.reading() as session:
            version, _ = self._datasets.find(session, version_id)
            return frozenset(
                session.scalars(
                    select(PassageRow.chunk_id)
                    .distinct()
                    .join(RowPassage, RowPassage.passage_key == PassageRow.key)
                    .join(MemberRecord, MemberRecord.rev == RowPassage.rev)
                    .where(MemberRecord.version_key == version.key)
                )
            )

    # The task

    def _request(
        self, chunk: Chunk, settings: PairSettings, context: CallContext
    ) -> GenerateRequest:
        return GenerateRequest(
            model_id=settings.model_id,
            messages=prompts.pair_messages(chunk, settings.kinds, settings.per_passage),
            context=context,
            max_output_tokens=TOKENS_PER_PAIR * settings.per_passage,
            response_schema=prompts.pair_schema(settings.kinds),
        )

    def ask(self, job: Job, steps: Sequence[Step]) -> list[GenerateRequest | Outcome]:
        settings = PairSettings.model_validate(job.settings)
        context = CallContext(
            project_id=job.project_id,
            line_id=job.line_id,
            job_id=job.run_id,
            prompt_version=self.prompt_version,
        )
        out: list[GenerateRequest | Outcome] = []
        for step in steps:
            try:
                chunk = self._datasets.curation.get_chunk(step.target)
            except ChunkNotFoundError:
                out.append(Outcome(failure="The passage is not there any more."))
                continue
            out.append(self._request(chunk, settings, context))
        return out

    def save(self, session: Session, job: Job, step: Step, result: GenerateResult) -> Outcome:
        chunk = self._datasets.curation.get_chunk(step.target)
        documents = documents_of(self._datasets.sources, [chunk.document_id])
        rows, failure = self._read(
            chunk, documents, result, PairSettings.model_validate(job.settings)
        )
        if rows:
            self._datasets.append(session, job.version_key, rows)
        return Outcome(made=len(rows), failure=failure)

    def fail(self, job: Job, step: Step, words: str) -> Outcome:
        return Outcome(failure=words)

    def finish(self, job: Job) -> None:
        self._datasets.after_change(job.version_id)

    @staticmethod
    def _read(
        chunk: Chunk,
        documents: Mapping[str, Any],
        result: GenerateResult,
        settings: PairSettings,
    ) -> tuple[list[NewRow], str | None]:
        """The pairs in an answer. An empty list is a good answer for a thin passage."""
        if result.status is not ResultStatus.COMPLETE:
            return [], words_for(result)
        written = result.data["pairs"]
        blank = NewRow(
            kind=RowKind.CHAT,
            messages=(),
            origin=RowOrigin.TEACHER,
            category=chunk.category_name,
            citations=(citation_of(chunk, documents.get(chunk.document_id)),),
            teacher=teacher_of(result.provenance),
        )
        rows: list[NewRow] = []
        asked: set[bytes] = set()
        for pair in written[: settings.per_passage]:
            question, answer = pair["question"].strip(), pair["answer"].strip()
            key = similar.text_key(question)
            if not question or not answer or key in asked:
                continue
            asked.add(key)
            rows.append(
                replace(
                    blank,
                    messages=(
                        Message(role="user", content=question),
                        Message(role="assistant", content=answer),
                    ),
                )
            )
        if written and not rows:
            return [], WORDS[ResultStatus.INVALID]
        return rows, None
