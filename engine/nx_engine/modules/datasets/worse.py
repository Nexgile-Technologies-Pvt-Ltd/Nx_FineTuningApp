"""Let a teacher model write a worse answer for each good one (DAT-2).

A preference row needs a better and a worse answer. The better one is an answer that is there
already, in this draft or in another version. The model gets it with its passages, puts exactly
one mistake into it, and says why the better answer is better.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.datasets import (
    DatasetRow,
    DatasetsError,
    Message,
    Mistake,
    NewRow,
    Preference,
    RowKind,
    RowPurpose,
    Split,
    VersionNotFoundError,
)
from nx_engine.contracts.llm import CallContext, GenerateRequest, GenerateResult, ResultStatus
from nx_engine.core.types import ContractModel, Id
from nx_engine.modules.datasets import prompts, store
from nx_engine.modules.datasets.answers import text_of, why_same
from nx_engine.modules.datasets.codec import decode, mended
from nx_engine.modules.datasets.estimate import Estimate, ask_now, count_up, spread
from nx_engine.modules.datasets.models import MemberRecord, PreferenceRecord, RowRecord
from nx_engine.modules.datasets.runs import WORDS, Job, Outcome, Run, RunKind, Step, words_for
from nx_engine.modules.datasets.sources_of import teacher_of
from nx_engine.modules.datasets.support import answer_of, question_of

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService

# So many pairs with the same prompt stay in a version: one for each kind of mistake (proposed).
MOST_PER_PROMPT = len(Mistake)
# Room for the reason and the JSON around a worse answer (proposed).
_LEAST_TOKENS = 400
# For a teacher that gave no reason of its own.
_REASONS = {
    Mistake.MISSING_STEP: "The worse answer leaves out a step or a condition.",
    Mistake.WRONG_FACT: "The worse answer states a wrong fact.",
    Mistake.WRONG_RULE: "The worse answer applies a wrong rule.",
}


class WorseSettings(ContractModel):
    """What the user chooses before a run."""

    model_id: str = Field(min_length=1, max_length=300)
    source_version_id: Id | None = Field(
        default=None,
        description="The version whose answers become the better ones. Empty: this draft",
    )
    mistakes: tuple[Mistake, ...] = Field(default=tuple(Mistake), min_length=1)
    per_prompt: int = Field(
        default=1,
        ge=1,
        le=MOST_PER_PROMPT,
        description="At most this many worse answers for each question",
    )
    skip_used: bool = Field(
        default=True, description="Leave out questions that already have a pair in this draft"
    )


class NoAnswersError(DatasetsError):
    code = "datasets.no_answers"


@dataclass(frozen=True, slots=True, kw_only=True)
class PreviewAnswer:
    row: DatasetRow
    pairs: tuple[NewRow, ...]
    # Why there are no pairs, when something went wrong.
    failure: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class WorsePreview:
    answers: tuple[PreviewAnswer, ...]
    estimate: Estimate
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class _Source:
    """An answer that gets a worse one, and the file that it came from."""

    row: DatasetRow
    import_key: int | None


class WorseAnswers:
    """The task that writes worse answers. See `runs.Task`."""

    purpose = Purpose.TEACHER
    prompt_version = prompts.WORSE_VERSION

    def __init__(self, datasets: DatasetsService) -> None:
        self._datasets = datasets

    # What the screens call

    def start(self, version_id: str, settings: WorseSettings) -> Run:
        """Write worse answers for every chosen row, in the background."""
        version = self._datasets.draft(version_id)
        self._datasets.require_allowed(
            settings.model_id, self.purpose, version.project_id, version.line_id
        )
        return self._datasets.runs.start(
            version_id,
            RunKind.WORSE,
            settings.model_dump(mode="json"),
            self._chosen(version_id, version.project_id, settings),
        )

    def preview(self, version_id: str, settings: WorseSettings) -> WorsePreview:
        """Write worse answers for a few rows and save nothing."""
        version = self._datasets.draft(version_id)
        decision = self._datasets.require_allowed(
            settings.model_id, self.purpose, version.project_id, version.line_id
        )
        chosen = self._chosen(version_id, version.project_id, settings)
        with self._datasets.reading() as session:
            sources = self._sources(
                session, settings.source_version_id or version_id, spread(chosen)
            )
        rows = [source.row for source in sources.values()]
        context = CallContext(
            project_id=version.project_id,
            line_id=version.line_id,
            prompt_version=self.prompt_version,
        )
        texts = self._datasets.support.texts(rows)
        answers = ask_now(
            self._datasets.llm(),
            self,
            [self._request(row, texts, settings, context) for row in rows],
        )
        items = []
        for row, answer in zip(rows, answers, strict=True):
            pairs, failure = self._read(row, answer, settings)
            items.append(PreviewAnswer(row=row, pairs=tuple(pairs), failure=failure))
        return WorsePreview(
            answers=tuple(items),
            estimate=count_up(answers, rows=sum(len(i.pairs) for i in items), steps=len(chosen)),
            warnings=decision.warnings,
        )

    def _chosen(self, version_id: str, project_id: str, settings: WorseSettings) -> list[str]:
        """The IDs of the rows whose answers can become the better ones.

        Only the training side counts. A question of the test side must not come back as a
        training row of another dataset.
        """
        m, r, p = MemberRecord, RowRecord, PreferenceRecord
        source_id = settings.source_version_id or version_id
        hidden = self._datasets.hidden_rows()
        with self._datasets.reading() as session:
            source, dataset = self._datasets.find(session, source_id)
            if dataset.project_id != project_id:
                raise VersionNotFoundError(
                    "This dataset version belongs to another project.",
                    next_step="Choose a version of this project.",
                )
            draft = self._datasets.find(session, version_id)[0]
            used = (
                set(
                    session.scalars(
                        select(p.prompt_key)
                        .distinct()
                        .join(m, m.rev == p.rev)
                        .where(m.version_key == draft.key)
                    )
                )
                if settings.skip_used
                else set()
            )
            found = session.execute(
                store.member_query()
                .where(
                    m.version_key == source.key,
                    m.left_out.is_(None),
                    m.split == Split.TRAIN.value,
                    r.kind == RowKind.CHAT.value,
                    r.purpose == RowPurpose.ANSWER.value,
                )
                .order_by(m.position)
                .execution_options(yield_per=store.BATCH)
            )
            out = []
            for item in found:
                messages = decode(item.messages)
                if (
                    item.row_id not in hidden
                    and _has_plain_answer(messages)
                    and store.prompt_key(messages[:-1]) not in used
                ):
                    out.append(item.row_id)
        if not out:
            raise NoAnswersError(
                "There is no answer to write a worse one for.",
                next_step="Choose a version with questions and answers on the training side, or "
                "allow questions that already have a pair."
                if settings.skip_used
                else "Choose a version with questions and answers on the training side.",
            )
        return out

    def _sources(
        self, session: Session, version_id: str, row_ids: Sequence[str]
    ) -> dict[str, _Source]:
        """The rows in the order of their IDs. One that is not there any more is missing."""
        key = self._datasets.find(session, version_id)[0].key
        found = session.execute(
            store.member_query().where(
                MemberRecord.version_key == key,
                MemberRecord.left_out.is_(None),
                RowRecord.row_id.in_(row_ids),
            )
        ).all()
        rows = {
            row.row_id: _Source(row=row, import_key=f.import_key)
            for row, f in zip(store.load(session, found), found, strict=True)
        }
        return {row_id: rows[row_id] for row_id in row_ids if row_id in rows}

    # The task

    def _request(
        self,
        row: DatasetRow,
        texts: dict[str, str | None],
        settings: WorseSettings,
        context: CallContext,
    ) -> GenerateRequest:
        answer = answer_of(row)
        passages = [text for c in row.citations if (text := texts.get(c.chunk_id)) is not None]
        # At most about one token for each character, also in Japanese.
        room = _LEAST_TOKENS + len(answer)
        return GenerateRequest(
            model_id=settings.model_id,
            messages=prompts.worse_messages(
                question_of(row), answer, passages, settings.mistakes, settings.per_prompt
            ),
            context=context,
            max_output_tokens=room * settings.per_prompt,
            response_schema=prompts.worse_schema(settings.mistakes),
        )

    def ask(self, job: Job, steps: Sequence[Step]) -> list[GenerateRequest | Outcome]:
        settings = WorseSettings.model_validate(job.settings)
        with self._datasets.reading() as session:
            sources = self._sources(
                session,
                settings.source_version_id or job.version_id,
                [step.target for step in steps],
            )
        texts = self._datasets.support.texts(source.row for source in sources.values())
        context = CallContext(
            project_id=job.project_id,
            line_id=job.line_id,
            job_id=job.run_id,
            prompt_version=self.prompt_version,
        )
        return [
            self._request(sources[step.target].row, texts, settings, context)
            if step.target in sources
            else Outcome(failure="The row is not in that version any more.")
            for step in steps
        ]

    def save(self, session: Session, job: Job, step: Step, result: GenerateResult) -> Outcome:
        settings = WorseSettings.model_validate(job.settings)
        version_id = settings.source_version_id or job.version_id
        source = self._sources(session, version_id, [step.target]).get(step.target)
        if source is None:
            return Outcome(failure="The row is not in that version any more.")
        rows, failure = self._read(source.row, result, settings)
        if rows:
            self._datasets.append(
                session,
                job.version_key,
                rows,
                import_key=source.import_key,
                written_at=source.row.written_at,
            )
        return Outcome(made=len(rows), failure=failure)

    def fail(self, job: Job, step: Step, words: str) -> Outcome:
        return Outcome(failure=words)

    def finish(self, job: Job) -> None:
        self._datasets.after_change(job.version_id)

    @staticmethod
    def _read(
        row: DatasetRow, result: GenerateResult, settings: WorseSettings
    ) -> tuple[list[NewRow], str | None]:
        """The pairs in an answer. An empty list is fine when no mistake fits."""
        if result.status is not ResultStatus.COMPLETE:
            return [], words_for(result)
        written: list[dict[str, Any]] = mended(result.data["answers"])
        blank = pair_of(row, teacher_of(result.provenance))
        better = text_of(blank.chosen)
        rows: list[NewRow] = []
        same: str | None = None
        for item in written:
            worse, mistake = item["answer"].strip(), Mistake(item["mistake"])
            if not worse or len(rows) == settings.per_prompt:
                continue
            others = [better, *(text_of(other.rejected) for other in rows)]
            if (
                found := next(filter(None, (why_same(o, worse) for o in others)), None)
            ) is not None:
                same = found
                continue
            rows.append(
                replace(
                    blank,
                    rejected=(Message(role="assistant", content=worse),),
                    preference=replace(
                        blank.preference or Preference(),
                        reason=item["reason"].strip() or _REASONS[mistake],
                        mistake=mistake,
                    ),
                )
            )
        if written and not rows:
            return [], WORDS[ResultStatus.INVALID] if same is None else f"No worse answer. {same}"
        return rows, None


def _has_plain_answer(messages: Sequence[Message]) -> bool:
    """The last message is an answer in words, and there is a question before it."""
    if len(messages) < 2 or messages[-1].role != "assistant" or messages[-1].tool_calls:
        return False
    return bool((messages[-1].content or "").strip())


def pair_of(row: DatasetRow, rejected_teacher: Any) -> NewRow:
    """A pair whose better answer is the last one of a chat row. The worse one is not there yet."""
    return NewRow(
        kind=RowKind.PREFERENCE,
        messages=row.messages[:-1],
        chosen=(replace(row.messages[-1], learn=True),),
        origin=row.origin,
        category=row.category,
        purpose=row.purpose,
        synthetic=row.synthetic,
        citations=row.citations,
        teacher=row.teacher,
        written_by=row.written_by,
        tools=row.tools,
        preference=Preference(rejected_teacher=rejected_teacher),
        trace_id=row.trace_id,
    )
