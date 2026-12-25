"""Write question and answer pairs from passages with a teacher model (DAT-1, DAT-11).

Every pair cites the passage it was made from, and names the teacher, its terms and the
version of the prompt. The licence gate is asked before a run starts, and by the `llm`
module again before each call.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.catalogue import LicenceDecision, Purpose
from nx_engine.contracts.curation import (
    MAX_PAGE_SIZE,
    Chunk,
    ChunkFilter,
    ChunkFlag,
    ChunkNotFoundError,
)
from nx_engine.contracts.datasets import (
    DatasetsError,
    DatasetVersion,
    Message,
    NewRow,
    RowKind,
    RowOrigin,
)
from nx_engine.contracts.llm import (
    CallContext,
    CallRefusedError,
    GenerateRequest,
    GenerateResult,
    ResultStatus,
)
from nx_engine.core.types import ContractModel
from nx_engine.modules.datasets import prompts, similar
from nx_engine.modules.datasets.models import MemberRecord, PassageRow, RowPassage
from nx_engine.modules.datasets.prompts import QuestionKind
from nx_engine.modules.datasets.runs import WORDS, Job, Outcome, Run, RunKind, Step
from nx_engine.modules.datasets.sources_of import citation_of, documents_of, teacher_of

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService

PREVIEW = 5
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


class TeacherNotAllowedError(DatasetsError):
    """The licence gate does not allow this model as a teacher."""

    code = "datasets.teacher_not_allowed"
    status = 403

    def __init__(self, decision: LicenceDecision) -> None:
        super().__init__(decision.reason, next_step=decision.next_step)
        self.decision = decision


class NoPassagesError(DatasetsError):
    code = "datasets.no_passages"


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
    passages_in_all: int
    # The rest is counted from the calls of this preview. None when there is nothing to go by.
    pairs_expected: int | None
    input_tokens: int | None
    output_tokens: int | None
    # None when nobody knows the price of the model.
    cost_micros: int | None
    currency: str | None
    # As if the calls came one after another. More at a time make it faster.
    seconds: int | None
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

    def allowed(
        self, settings: PairSettings, project_id: str, line_id: str | None
    ) -> LicenceDecision:
        """Ask the licence gate. It says no before anything is saved or sent."""
        decision = self._datasets.catalogue.licence_check(
            settings.model_id, Purpose.TEACHER, project_id=project_id, line_id=line_id
        )
        if not decision.allowed:
            raise TeacherNotAllowedError(decision)
        return decision

    def _draft(self, version_id: str) -> DatasetVersion:
        """The version, when it can still get rows."""
        with self._datasets.reading() as session:
            self._datasets.find_draft(session, version_id)
        return self._datasets.get_version(version_id)

    def start(self, version_id: str, settings: PairSettings) -> Run:
        """Write pairs for every chosen passage, in the background."""
        version = self._draft(version_id)
        self.allowed(settings, version.project_id, version.line_id)
        targets = [chunk.id for chunk in self._chosen(version_id, version.project_id, settings)]
        if not targets:
            raise self._nothing(settings)
        return self._datasets.runs.start(
            version_id, RunKind.PAIRS, settings.model_dump(mode="json"), targets
        )

    def groups(self, version_id: str) -> list[PassageGroup]:
        """The passages of the project by category, those without a category last."""
        version = self._datasets.get_version(version_id)
        used = self._used(version_id)
        groups: dict[str | None, PassageGroup] = {}
        for chunk in self._passages(version.project_id):
            group = groups.setdefault(
                chunk.category_id,
                PassageGroup(category_id=chunk.category_id, name=chunk.category_name),
            )
            group.passages += 1
            group.without_rows += chunk.id not in used
        return sorted(groups.values(), key=lambda g: (g.category_id is None, g.name or ""))

    def preview(self, version_id: str, settings: PairSettings) -> Preview:
        """Write pairs for a few passages and save nothing."""
        version = self._draft(version_id)
        decision = self.allowed(settings, version.project_id, version.line_id)
        chunks = list(self._chosen(version_id, version.project_id, settings))
        if not chunks:
            raise self._nothing(settings)
        # Spread over the documents, because the first pages are often not like the rest.
        count = min(PREVIEW, len(chunks))
        sample = [chunks[index * len(chunks) // count] for index in range(count)]
        requests = [
            self._request(
                chunk,
                settings,
                CallContext(
                    project_id=version.project_id,
                    line_id=version.line_id,
                    prompt_version=self.prompt_version,
                ),
            )
            for chunk in sample
        ]
        answers: dict[int, GenerateResult] = {}
        for index, answer in self._datasets.llm().generate_many(requests, Purpose.TEACHER):
            if isinstance(answer, CallRefusedError):
                raise PreviewRefusedError(answer.detail, next_step=answer.next_step)
            answers[index] = answer
        documents = documents_of(self._datasets.sources, [c.document_id for c in sample])
        passages = []
        for index, chunk in enumerate(sample):
            rows, failure = self._read(chunk, documents, answers[index], settings)
            passages.append(PreviewPassage(chunk=chunk, pairs=tuple(rows), failure=failure))
        return self._estimate(passages, list(answers.values()), len(chunks), decision.warnings)

    @staticmethod
    def _estimate(
        passages: Sequence[PreviewPassage],
        answers: Sequence[GenerateResult],
        in_all: int,
        warnings: tuple[str, ...],
    ) -> Preview:
        good = [a for a in answers if a.status is ResultStatus.COMPLETE]
        costs = [a.cost_micros for a in good]

        def scale(total: float) -> int:
            return round(total / len(good) * in_all)

        return Preview(
            passages=tuple(passages),
            passages_in_all=in_all,
            pairs_expected=scale(sum(len(p.pairs) for p in passages)) if good else None,
            input_tokens=scale(sum(a.usage.input_tokens for a in good)) if good else None,
            output_tokens=scale(sum(a.usage.output_tokens for a in good)) if good else None,
            cost_micros=scale(sum(c for c in costs if c is not None))
            if good and None not in costs
            else None,
            currency=good[0].currency if good else None,
            # An answer from the cache takes no time and says nothing about the others.
            seconds=scale(sum(a.duration_ms for a in good) / 1000)
            if good and not any(a.from_cache for a in good)
            else None,
            warnings=warnings,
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
        found = self._passages(project_id, settings.category_ids, settings.document_ids)
        return (chunk for chunk in found if chunk.id not in used)

    def _passages(
        self,
        project_id: str,
        category_ids: tuple[str, ...] = (),
        document_ids: tuple[str, ...] = (),
    ) -> Iterator[Chunk]:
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
            words = WORDS.get(result.status, "The service failed.")
            return [], words if result.error is None else result.error.detail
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


class PreviewRefusedError(DatasetsError):
    """A budget, a rule for outgoing data or the licence gate stopped the preview."""

    code = "datasets.preview_refused"
    status = 403
