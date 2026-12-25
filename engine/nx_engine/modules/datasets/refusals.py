"""Messages that the model should refuse, from the list that the user controls (DAT-5).

The list belongs to the model line, see `mix.py`. Each entry says what to refuse and what the model
answers then, word for word. The examples that the user typed become rows as they are. A teacher
can write more messages of the same kind. It never writes the answer.

At most a set share of the rows are refusals. With too many of them, a model also refuses normal
questions.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.datasets import (
    Message,
    NewRow,
    RowKind,
    RowOrigin,
    RowPurpose,
    TeacherRecord,
)
from nx_engine.contracts.llm import CallContext, GenerateRequest, GenerateResult, ResultStatus
from nx_engine.contracts.security import AuditResult
from nx_engine.core.types import ContractModel
from nx_engine.modules.datasets import prompts, similar
from nx_engine.modules.datasets.codec import decode, mended, questions
from nx_engine.modules.datasets.estimate import Estimate, ask_now, count_up, spread
from nx_engine.modules.datasets.fill import NothingToFillError, new_ones
from nx_engine.modules.datasets.mix import MixSettings, RefusalTopic, room
from nx_engine.modules.datasets.models import MemberRecord, RowRecord
from nx_engine.modules.datasets.runs import WORDS, WORK, Job, Outcome, Run, RunKind, Step, words_for
from nx_engine.modules.datasets.sources_of import teacher_of

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService

# So many messages are asked for in one call (proposed).
PER_CALL = 10
_TOKENS_PER_MESSAGE = 150
# So many messages that are there already go into a prompt.
_SHOWN = 30


class RefusalSettings(ContractModel):
    model_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=300,
        description="The teacher that writes more messages. Without one, only the examples of the "
        "list become rows",
    )
    per_topic: int = Field(
        default=20, ge=1, le=1000, description="Rows for each entry of the list, at most"
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class PreviewTopic:
    topic: str
    answer: str
    messages: tuple[str, ...]
    failure: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class RefusalPreview:
    topics: tuple[PreviewTopic, ...]
    # The rows that the examples of the list give.
    examples: int
    # None when no teacher was asked.
    estimate: Estimate | None
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class RefusalResult:
    # Rows from the examples of the list.
    added: int
    # The run of the teacher, when there is one.
    run: Run | None


@dataclass(frozen=True, slots=True, kw_only=True)
class _Plan:
    examples: list[NewRow]
    targets: list[tuple[RefusalTopic, int]]
    warnings: tuple[str, ...]


def _row(topic: RefusalTopic, message: str, user: str | None = None) -> NewRow:
    return NewRow(
        kind=RowKind.CHAT,
        messages=(
            Message(role="user", content=message),
            Message(role="assistant", content=topic.answer),
        ),
        origin=RowOrigin.PERSON,
        purpose=RowPurpose.REFUSAL,
        written_by=user,
    )


class Refusals:
    """The task that writes messages to refuse. See `runs.Task`."""

    purpose = Purpose.TEACHER
    prompt_version = prompts.REFUSALS_VERSION

    def __init__(self, datasets: DatasetsService) -> None:
        self._datasets = datasets

    # What the screens call

    def start(self, version_id: str, settings: RefusalSettings) -> RefusalResult:
        """Add the examples of the list, and let a teacher write more messages like them."""
        version = self._datasets.draft(version_id)
        if settings.model_id is not None:
            self._datasets.require_allowed(
                settings.model_id, self.purpose, version.project_id, version.line_id
            )
            # Here, and not only at the start of the run: until then no example is added.
            self._datasets.require_teacher(
                version_id, settings.model_id, self.purpose, WORK[RunKind.REFUSALS]
            )
        with self._datasets.session() as session:
            found, dataset = self._datasets.find_draft(session, version_id)
            plan = self._plan(session, found.key, self._mix(session, version_id), settings)
            if plan.examples:
                self._datasets.append(session, found.key, plan.examples)
                self._datasets.audit.record(
                    "datasets.rows_added",
                    "dataset_version",
                    version_id,
                    {"row_count": len(plan.examples)},
                    result=AuditResult.SUCCEEDED,
                    project_id=dataset.project_id,
                    session=session,
                )
        if plan.examples:
            self._datasets.after_change(version_id)
        run = None
        if plan.targets:
            run = self._datasets.runs.start(
                version_id,
                RunKind.REFUSALS,
                settings.model_dump(mode="json"),
                [f"{topic.topic}\n{count}" for topic, count in plan.targets],
            )
        return RefusalResult(added=len(plan.examples), run=run)

    def preview(self, version_id: str, settings: RefusalSettings) -> RefusalPreview:
        """Show what the list gives, with a few calls to the teacher. Nothing is saved."""
        version = self._datasets.draft(version_id)
        warnings: tuple[str, ...] = ()
        if settings.model_id is not None:
            warnings = self._datasets.require_allowed(
                settings.model_id, self.purpose, version.project_id, version.line_id
            ).warnings
        with self._datasets.reading() as session:
            found, _ = self._datasets.find_draft(session, version_id)
            plan = self._plan(session, found.key, self._mix(session, version_id), settings)
            sample = spread(plan.targets)
            requests = [
                self._request(
                    topic,
                    count,
                    settings.model_id or "",
                    self._there(session, found.key, topic),
                    CallContext(
                        project_id=version.project_id,
                        line_id=version.line_id,
                        prompt_version=self.prompt_version,
                    ),
                )
                for topic, count in sample
            ]
        answers = ask_now(self._datasets.llm(), self, requests) if requests else []
        topics = []
        for (topic, count), answer in zip(sample, answers, strict=True):
            rows, failure = self._read(topic, count, answer)
            messages = tuple(row.messages[0].content or "" for row in rows)
            topics.append(
                PreviewTopic(
                    topic=topic.topic, answer=topic.answer, messages=messages, failure=failure
                )
            )
        return RefusalPreview(
            topics=tuple(topics),
            examples=len(plan.examples),
            estimate=count_up(
                answers, rows=sum(len(t.messages) for t in topics), steps=len(plan.targets)
            )
            if answers
            else None,
            warnings=(*plan.warnings, *warnings),
        )

    def _mix(self, session: Session, version_id: str) -> MixSettings:
        version, _ = self._datasets.find(session, version_id)
        return self._datasets.mixes.plan(session, version).settings

    def _left(self, session: Session, version_key: int, mix: MixSettings) -> int:
        counts = self._datasets.mixes.counts(session, version_key)
        return room(counts.rows - counts.refusals, mix.most_refusals) - counts.refusals

    def _plan(
        self, session: Session, version_key: int, mix: MixSettings, settings: RefusalSettings
    ) -> _Plan:
        if not mix.refusals:
            raise NothingToFillError(
                "The list of what the model should refuse is empty.",
                next_step="Add an entry to the list on “Categories” first.",
            )
        left = self._left(session, version_key, mix)
        limit = f"at most {mix.most_refusals}% of the rows may be refusals"
        if left <= 0:
            raise NothingToFillError(
                f"There is no room for refusals, because {limit}.",
                next_step="Write other rows first, or raise the limit on “Categories”.",
            )
        examples: list[NewRow] = []
        targets: list[tuple[RefusalTopic, int]] = []
        wanted = 0
        for topic in mix.refusals:
            there = len(self._there(session, version_key, topic, most=None))
            free = max(0, settings.per_topic - there)
            typed = [_row(topic, text, self._datasets.user()) for text in topic.examples]
            new = new_ones(session, version_key, typed)
            examples += new[:free]
            wanted += min(free, len(new))
            more = free - min(free, len(new)) if settings.model_id is not None else 0
            wanted += more
            while more > 0:
                targets.append((topic, min(more, PER_CALL)))
                more -= PER_CALL
        warnings: tuple[str, ...] = ()
        if wanted > left:
            warnings = (f"Only {left:,} rows are added, because {limit}.",)
        if not examples and not targets:
            raise NothingToFillError(
                "Every entry of the list has its rows already.",
                next_step="Raise the number of rows for each entry, add examples, or choose a "
                "teacher that writes more.",
            )
        return _Plan(
            examples=examples[:left],
            targets=targets if len(examples) < left else [],
            warnings=warnings,
        )

    def _there(
        self, session: Session, version_key: int, topic: RefusalTopic, *, most: int | None = _SHOWN
    ) -> list[str]:
        """The messages of the version that get the answer of this entry, the newest first."""
        m, r = MemberRecord, RowRecord
        hidden = self._datasets.hidden_rows()
        out = []
        for row_id, stored in session.execute(
            select(r.row_id, r.messages)
            .join(m, m.rev == r.rev)
            .where(
                m.version_key == version_key,
                m.left_out.is_(None),
                r.purpose == RowPurpose.REFUSAL.value,
            )
            .order_by(m.position.desc())
        ):
            messages = decode(stored)
            if row_id not in hidden and messages[-1].content == topic.answer:
                out += questions(messages)[-1:]
                if most is not None and len(out) >= most:
                    break
        return out

    # The task

    def _request(
        self,
        topic: RefusalTopic,
        count: int,
        model_id: str,
        there: Sequence[str],
        context: CallContext,
    ) -> GenerateRequest:
        known = tuple(dict.fromkeys((*topic.examples[:_SHOWN], *there)))
        return GenerateRequest(
            model_id=model_id,
            messages=prompts.refusal_messages(topic.topic, count, known),
            context=context,
            max_output_tokens=_TOKENS_PER_MESSAGE * count,
            response_schema=prompts.refusal_schema(),
        )

    @staticmethod
    def _of(step: Step, mix: MixSettings) -> tuple[RefusalTopic | None, int]:
        name, count = step.target.rsplit("\n", 1)
        return next((t for t in mix.refusals if t.topic == name), None), int(count)

    def ask(self, job: Job, steps: Sequence[Step]) -> list[GenerateRequest | Outcome]:
        context = CallContext(
            project_id=job.project_id,
            line_id=job.line_id,
            job_id=job.run_id,
            prompt_version=self.prompt_version,
        )
        out: list[GenerateRequest | Outcome] = []
        with self._datasets.reading() as session:
            mix = self._mix(session, job.version_id)
            for step in steps:
                topic, count = self._of(step, mix)
                if topic is None:
                    out.append(Outcome(failure="This entry is not in the list any more."))
                    continue
                there = self._there(session, job.version_key, topic)
                out.append(self._request(topic, count, job.model_id, there, context))
        return out

    def save(self, session: Session, job: Job, step: Step, result: GenerateResult) -> Outcome:
        mix = self._mix(session, job.version_id)
        topic, count = self._of(step, mix)
        if topic is None:
            return Outcome(failure="This entry is not in the list any more.")
        rows, failure = self._read(topic, count, result)
        rows = new_ones(session, job.version_key, rows)
        rows = rows[: max(0, self._left(session, job.version_key, mix))]
        if rows:
            self._datasets.append(session, job.version_key, rows)
        return Outcome(made=len(rows), failure=failure)

    def fail(self, job: Job, step: Step, words: str) -> Outcome:
        return Outcome(failure=words)

    def finish(self, job: Job) -> None:
        self._datasets.after_change(job.version_id)

    @staticmethod
    def _read(
        topic: RefusalTopic, count: int, result: GenerateResult
    ) -> tuple[list[NewRow], str | None]:
        if result.status is not ResultStatus.COMPLETE:
            return [], words_for(result)
        teacher: TeacherRecord = teacher_of(result.provenance)
        said = mended(result.data["messages"])
        texts = {similar.text_key(m["message"]): m["message"].strip() for m in reversed(said)}
        rows = [
            NewRow(
                kind=RowKind.CHAT,
                messages=_row(topic, text).messages,
                origin=RowOrigin.TEACHER,
                purpose=RowPurpose.REFUSAL,
                teacher=teacher,
            )
            for text in reversed(texts.values())
            if text
        ]
        if said and not rows:
            return [], WORDS[ResultStatus.INVALID]
        return rows[:count], None
