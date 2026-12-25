"""An approved teacher writes better answers to stored requests, and a judge compares them (TRC-4).

The licence gate and a person decide first whether this model may do so. What the teacher writes
waits in the review like any other better answer, and nothing here changes the first one.
"""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextvars import copy_context
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from itertools import batched
from typing import Any

from sqlalchemy import select

from nx_engine.contracts.catalogue import CatalogueError, LicenceDecision
from nx_engine.contracts.datasets import TeacherRecord
from nx_engine.contracts.llm import (
    CallContext,
    CallRefusedError,
    CancelToken,
    GenerateRequest,
    GenerateResult,
    LocalOnlyError,
    Message,
    Provenance,
    Purpose,
    ResultStatus,
    TextTooLongError,
)
from nx_engine.contracts.registry import GateEvidence, GateKind, GateRequest, GateSubject
from nx_engine.contracts.traces import (
    AgentTrace,
    CaseSide,
    PartKind,
    TraceNotFoundError,
    TracesError,
)
from nx_engine.core.ids import new_id
from nx_engine.modules.traces.better import Better, BetterState, BetterWriter, trace_to_change
from nx_engine.modules.traces.cleaning import TextNotStoredError, clean_texts
from nx_engine.modules.traces.models import BetterRow, RewriteRow
from nx_engine.modules.traces.ports import JOB_REWRITE, Ports
from nx_engine.modules.traces.prompts import (
    JUDGE_SCHEMA,
    JUDGE_VERSION,
    REWRITE_SCHEMA,
    REWRITE_VERSION,
    ask_judge,
    ask_teacher,
)
from nx_engine.modules.traces.reading import Reading

MOST_TRACES = 1_000
"""Requests in one go (proposed)."""
LONGEST_WISHES = 2_000
LONGEST_TOKENS = 4_096
"""Of a new answer (proposed)."""
_BATCH = 16
"""After so many requests everything is saved, so that a stop loses little."""


class RewriteState(StrEnum):
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class RewriteOutcome(StrEnum):
    """What became of one request. ``WORSE`` and ``NOT_JUDGED`` are a part of ``WRITTEN``."""

    WRITTEN = "written"
    WORSE = "worse"
    NOT_JUDGED = "not_judged"
    """There was a judge, and it gave no scores, or there was no first answer to compare with."""
    SAME = "same"
    """The teacher wrote the first answer again."""
    ALREADY = "already"
    """This teacher has written one with the same wishes, and nobody has rejected it."""
    FOR_TESTING = "for_testing"
    """The case is for testing, or was kept out, so nobody can train with it."""
    NO_TEXT = "no_text"
    """It has pictures or files, or the agent called a tool instead of answering."""
    TOO_LONG = "too_long"
    STAYS_HERE = "stays_here"
    """These texts may not leave the systems of the company, and this model runs elsewhere."""
    NO_ANSWER = "no_answer"
    """The teacher declined, or gave no whole answer."""
    GONE = "gone"


class ModelNotAllowedError(TracesError):
    code = "traces.model_not_allowed"
    status = 409


class RewriteNotPossibleError(TracesError):
    code = "traces.rewrite_not_possible"


class RewriteNotFoundError(TracesError):
    code = "traces.rewrite_not_found"
    status = 404
    next_step = "Load the page again."


@dataclass(frozen=True, slots=True, kw_only=True)
class RewriteWish:
    teacher_id: str
    judge_id: str | None = None
    wishes: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class HowFar:
    done: int
    total: int
    is_over: bool


@dataclass(frozen=True, slots=True)
class _New:
    """An answer of the teacher, clean and not saved yet."""

    trace: AgentTrace
    text: str
    teacher: Mapping[str, Any]


@dataclass(slots=True)
class _Batch:
    counts: Counter[RewriteOutcome] = field(default_factory=Counter)
    new: list[_New] = field(default_factory=list)
    verdicts: dict[str, dict[str, Any]] = field(default_factory=dict)
    """By the ID of the trace."""
    results: list[GenerateResult] = field(default_factory=list)
    refusal: CallRefusedError | None = None
    """No other request would go better."""


class _Work:
    def __init__(self) -> None:
        self.cancel = CancelToken()
        self.over = threading.Event()
        self.error: BaseException | None = None


class Rewriting:
    def __init__(self, ports: Ports, reading: Reading, better: Better) -> None:
        self._ports = ports
        self._reading = reading
        self._better = better
        self._works: dict[str, _Work] = {}
        self._lock = threading.Lock()

    # Starting

    def start(self, project_id: str, trace_ids: Sequence[str], wish: RewriteWish) -> RewriteRow:
        """Raises ModelNotAllowedError when the licence gate says no, and GateOpenError of the
        ``registry`` while a person still has to decide about this model."""
        wanted = list(dict.fromkeys(trace_ids))
        if not wanted:
            raise RewriteNotPossibleError(
                "No request was chosen.", next_step="Choose the answers that were not good."
            )
        if len(wanted) > MOST_TRACES:
            raise RewriteNotPossibleError(
                f"One go takes up to {MOST_TRACES:,} requests, and these are {len(wanted):,}.",
                next_step="Choose fewer of them, or take a sample.",
            )
        if wish.judge_id == wish.teacher_id:
            raise RewriteNotPossibleError(
                "The teacher would judge its own answers.",
                next_step="Choose another model as the judge, or none.",
            )
        here = self._reading.some(wanted)
        if any(trace.project_id != project_id for trace in here.values()) or not here:
            raise TraceNotFoundError("These traces are not here any more.")
        self._ask(project_id, wish.teacher_id, Purpose.TEACHER, len(here))
        if wish.judge_id is not None:
            self._ask(project_id, wish.judge_id, Purpose.JUDGE_SHAPING, 2 * len(here))
        row = RewriteRow(
            id=new_id(),
            project_id=project_id,
            teacher_id=wish.teacher_id,
            judge_id=wish.judge_id,
            wishes=wish.wishes.strip()[:LONGEST_WISHES],
            trace_ids=wanted,
            done=0,
            state=RewriteState.RUNNING,
            counts={},
            cost_micros=0,
            currency="USD",
            made_by=self._ports.security.identity.current().name,
            made_at=self._ports.now(),
        )
        with self._ports.session() as session:
            session.add(row)
            self._ports.security.audit.record(
                "traces.rewriting_started",
                "trace_rewrite",
                row.id,
                {
                    "teacher": wish.teacher_id,
                    "judge": wish.judge_id,
                    "trace_count": len(wanted),
                },
                project_id=project_id,
                session=session,
            )
        job_id = self._ports.jobs.submit(
            JOB_REWRITE,
            {"rewrite_id": row.id},
            project_id,
            title=f"Better answers by {self._name(wish.teacher_id)}",
            screen_path=f"/traces/rewrites/{row.id}?project={project_id}",
        )
        with self._ports.session() as session:
            there = session.get_one(RewriteRow, row.id)
            there.job_id = job_id
        return there

    def _ask(self, project_id: str, model_id: str, purpose: Purpose, steps: int) -> None:
        decision = self._ports.catalogue().licence_check(
            model_id, purpose, project_id=project_id, only_look=True
        )
        if not decision.allowed:
            raise ModelNotAllowedError(decision.reason, next_step=decision.next_step)
        self._ports.gates().require(_question(project_id, decision, purpose, steps))

    def _name(self, model_id: str) -> str:
        try:
            return self._ports.catalogue().get_model(model_id).name
        except CatalogueError:
            return model_id

    # Looking

    def rows(self, project_id: str) -> Sequence[RewriteRow]:
        """The last 100, the newest first."""
        found = (
            select(RewriteRow)
            .where(RewriteRow.project_id == project_id)
            .order_by(RewriteRow.made_at.desc(), RewriteRow.id.desc())
            .limit(100)
        )
        with self._ports.read_session() as session:
            return session.scalars(found).all()

    def row(self, rewrite_id: str) -> RewriteRow:
        with self._ports.read_session() as session:
            row = session.get(RewriteRow, rewrite_id)
        if row is None:
            raise RewriteNotFoundError("This work is not here any more.")
        return row

    def stop(self, rewrite_id: str) -> None:
        """The person does not want the rest. What was written stays."""
        row = self.row(rewrite_id)
        if row.job_id is not None and self._ports.jobs.is_active(row.job_id):
            self._ports.jobs.cancel(row.job_id)

    # The work, in a thread of the engine that the job follows

    def begin(self, rewrite_id: str) -> None:
        """Starts the work, or goes on where it was saved last."""
        with self._lock:
            before = self._works.get(rewrite_id)
            if before is not None and not (before.over.is_set() or before.cancel.cancelled):
                return
            work = self._works[rewrite_id] = _Work()
        # The person who started it stays the one who acts.
        context = copy_context()
        threading.Thread(
            target=lambda: context.run(self._follow, rewrite_id, work, before),
            name="traces-rewrite",
            daemon=True,
        ).start()

    def how_far(self, rewrite_id: str) -> HowFar:
        """Raises what ended the work."""
        work = self._works.get(rewrite_id)
        is_over = work is None or work.over.is_set()
        row = self.row(rewrite_id)
        if work is not None and is_over and work.error is not None:
            raise work.error
        return HowFar(done=row.done, total=len(row.trace_ids), is_over=is_over)

    def halt(self, rewrite_id: str, *, wait_seconds: float = 0.0) -> None:
        if (work := self._works.get(rewrite_id)) is not None:
            work.cancel.cancel()
            work.over.wait(wait_seconds)

    def close(self) -> None:
        for rewrite_id in list(self._works):
            self.halt(rewrite_id, wait_seconds=5.0)

    def end(
        self,
        rewrite_id: str,
        state: RewriteState,
        problem: str | None = None,
        next_step: str | None = None,
    ) -> None:
        """Notes how it ended, once."""
        self.halt(rewrite_id)
        self._works.pop(rewrite_id, None)
        with self._ports.session() as session:
            row = session.get(RewriteRow, rewrite_id, with_for_update=True)
            if row is None or row.state != RewriteState.RUNNING:
                return
            row.state, row.done_at = state, self._ports.now()
            row.problem, row.next_step = problem, next_step
            self._ports.security.audit.record(
                "traces.rewriting_ended",
                "trace_rewrite",
                rewrite_id,
                {
                    "state": state.value,
                    "trace_count": row.done,
                    "written_count": row.counts.get(RewriteOutcome.WRITTEN, 0),
                    "worse_count": row.counts.get(RewriteOutcome.WORSE, 0),
                },
                project_id=row.project_id,
                session=session,
            )

    def _follow(self, rewrite_id: str, work: _Work, before: _Work | None) -> None:
        if before is not None:
            before.over.wait()  # It was told to stop, and still saves what it has.
        try:
            self._run(rewrite_id, work.cancel)
        except BaseException as error:
            work.error = error
        finally:
            work.over.set()

    def _run(self, rewrite_id: str, cancel: CancelToken) -> None:
        row = self.row(rewrite_id)
        for ids in batched(row.trace_ids[row.done :], _BATCH):
            if cancel.cancelled:
                return
            batch = _Batch()
            traces = self._to_ask(row, ids, batch)
            self._write(row, traces, batch, cancel)
            if row.judge_id is not None and batch.refusal is None:
                self._judge(row, batch, cancel)
            if cancel.cancelled and row.judge_id is not None:
                # `llm` keeps the answers of the teacher, so asking again costs nothing.
                batch.new = [it for it in batch.new if it.trace.id in batch.verdicts]
            is_whole = batch.refusal is None and not cancel.cancelled
            self._save(row, batch, len(ids) if is_whole else 0)
            if batch.refusal is not None:
                raise RewriteNotPossibleError(
                    batch.refusal.detail, next_step=batch.refusal.next_step
                ) from None

    def _to_ask(self, row: RewriteRow, ids: Sequence[str], batch: _Batch) -> list[AgentTrace]:
        here = self._reading.some(ids)
        already = self._already(row, ids)
        found = []
        for trace_id in ids:
            trace = here.get(trace_id)
            if already.get(trace_id):
                continue  # Written before the work was stopped, and counted then.
            outcome = (
                RewriteOutcome.GONE
                if trace is None
                else RewriteOutcome.FOR_TESTING
                if trace.side in {CaseSide.TESTING, CaseSide.KEPT_OUT}
                else RewriteOutcome.ALREADY
                if trace_id in already
                else None
                if _is_for_a_teacher(trace)
                else RewriteOutcome.NO_TEXT
            )
            if outcome is not None:
                batch.counts[outcome] += 1
            elif trace is not None:
                found.append(trace)
        return found

    def _already(self, row: RewriteRow, ids: Sequence[str]) -> dict[str, bool]:
        """Requests with such an answer, and whether it is from this work itself. Somebody can
        start the same again, for example after the budget was at its end."""
        found = (
            select(BetterRow.trace_id, BetterRow.rewrite_id)
            .join(RewriteRow, RewriteRow.id == BetterRow.rewrite_id)
            .where(
                BetterRow.trace_id.in_(ids),
                BetterRow.state != BetterState.REJECTED,
                RewriteRow.teacher_id == row.teacher_id,
                RewriteRow.wishes == row.wishes,
            )
        )
        with self._ports.read_session() as session:
            rows = session.execute(found).all()
        mine = {trace_id for trace_id, rewrite_id in rows if rewrite_id == row.id}
        return {trace_id: trace_id in mine for trace_id, _ in rows}

    def _write(
        self, row: RewriteRow, traces: Sequence[AgentTrace], batch: _Batch, cancel: CancelToken
    ) -> None:
        requests = [
            _request(row, trace, row.teacher_id, ask_teacher(trace, row.wishes), Purpose.TEACHER)
            for trace in traces
        ]
        for place, result in self._many(requests, Purpose.TEACHER, batch, cancel):
            trace = traces[place]
            outcome = _why_none(result)
            if outcome is not None:
                batch.counts[outcome] += 1
                continue
            assert isinstance(result, GenerateResult)
            try:
                [text] = clean_texts(
                    self._ports.cleaner, row.project_id, [str(result.data["answer"]).strip()]
                )
            except TextNotStoredError:
                batch.counts[RewriteOutcome.NO_ANSWER] += 1
                continue
            if not text:
                batch.counts[RewriteOutcome.NO_ANSWER] += 1
            elif text == trace.answer_text.strip():
                batch.counts[RewriteOutcome.SAME] += 1
            else:
                batch.new.append(_New(trace, text, _record(result.provenance)))

    def _judge(self, row: RewriteRow, batch: _Batch, cancel: CancelToken) -> None:
        """Each pair in both orders, because many judges prefer the first answer or the second."""
        assert row.judge_id is not None
        pairs = [new for new in batch.new if new.trace.answer_text.strip()]
        requests = []
        for new in pairs:
            first = new.trace.answer_text
            for answers in ((first, new.text), (new.text, first)):
                asked = ask_judge(new.trace, *answers)
                requests.append(
                    _request(row, new.trace, row.judge_id, asked, Purpose.JUDGE_SHAPING)
                )
        scores: dict[int, tuple[float, float]] = {}
        said_by: Provenance | None = None
        for place, result in self._many(requests, Purpose.JUDGE_SHAPING, batch, cancel):
            if _why_none(result) is None:
                assert isinstance(result, GenerateResult)
                a, b = float(result.data["score_a"]), float(result.data["score_b"])
                scores[place] = (a, b) if place % 2 == 0 else (b, a)
                said_by = result.provenance
        for number, new in enumerate(pairs):
            both = [scores.get(2 * number), scores.get(2 * number + 1)]
            if said_by is None or None in both:
                continue
            known = [it for it in both if it is not None]
            batch.verdicts[new.trace.id] = {
                "first": sum(first for first, _ in known) / 2,
                "new": sum(new for _, new in known) / 2,
                "judge": _record(said_by),
            }

    def _many(
        self,
        requests: Sequence[GenerateRequest],
        purpose: Purpose,
        batch: _Batch,
        cancel: CancelToken,
    ) -> Iterator[tuple[int, GenerateResult | CallRefusedError]]:
        """Notes the costs, and what makes it useless to go on."""
        stop = CancelToken()
        undo = cancel.on_cancel(stop.cancel)
        try:
            for place, result in self._ports.llm().generate_many(requests, purpose, cancel=stop):
                if isinstance(result, GenerateResult):
                    batch.results.append(result)
                    if result.status is ResultStatus.CANCELLED:
                        continue
                elif not isinstance(result, LocalOnlyError | TextTooLongError):
                    batch.refusal = batch.refusal or result
                    stop.cancel()
                    continue
                yield place, result
        finally:
            undo()

    def _save(self, row: RewriteRow, batch: _Batch, done: int) -> None:
        name = self._name(row.teacher_id)
        with self._ports.session() as session:
            there = session.get(RewriteRow, row.id, with_for_update=True)
            if there is None:
                return  # The project was deleted.
            for new in batch.new:
                try:
                    trace = trace_to_change(session, new.trace.id, self._ports.now())
                except TraceNotFoundError:
                    batch.counts[RewriteOutcome.GONE] += 1
                    continue
                better = self._better.add(session, trace, new.text, BetterWriter.TEACHER, name)
                verdict = batch.verdicts.get(new.trace.id)
                better.rewrite_id = row.id
                better.teacher, better.judge = dict(new.teacher), verdict
                better.is_worse = verdict is not None and verdict["new"] < verdict["first"]
                batch.counts[RewriteOutcome.WRITTEN] += 1
                batch.counts[RewriteOutcome.WORSE] += better.is_worse
                batch.counts[RewriteOutcome.NOT_JUDGED] += (
                    verdict is None and row.judge_id is not None
                )
            if done:
                there.done += done
            else:
                # The next time, these are asked again, and only what was written is not.
                batch.counts = Counter(
                    {it: batch.counts[it] for it in _WRITTEN if batch.counts[it]}
                )
            there.counts = dict(Counter(there.counts) + batch.counts)
            for result in batch.results:
                known = there.cost_micros is not None and result.cost_micros is not None
                there.cost_micros = (
                    there.cost_micros + result.cost_micros  # type: ignore[operator]
                    if known
                    else None
                )
                there.currency = result.currency


_WRITTEN = (RewriteOutcome.WRITTEN, RewriteOutcome.WORSE, RewriteOutcome.NOT_JUDGED)


def _is_for_a_teacher(trace: AgentTrace) -> bool:
    """A teacher writes text. What the agent did with a tool cannot be written again here."""
    if not trace.messages or trace.messages[-1].role == "assistant" or not trace.question.strip():
        return False
    parts = [part for message in trace.messages for part in message.parts]
    if trace.answer is not None:
        if any(part.kind is PartKind.TOOL_CALL for part in trace.answer.parts):
            return False
        parts += trace.answer.parts
    return all(part.is_supported for part in parts)


def _request(
    row: RewriteRow,
    trace: AgentTrace,
    model_id: str,
    messages: tuple[Message, ...],
    purpose: Purpose,
) -> GenerateRequest:
    is_teacher = purpose is Purpose.TEACHER
    return GenerateRequest(
        model_id=model_id,
        messages=messages,
        context=CallContext(
            project_id=row.project_id,
            line_id=trace.line_id,
            job_id=row.job_id,
            prompt_version=REWRITE_VERSION if is_teacher else JUDGE_VERSION,
        ),
        max_output_tokens=LONGEST_TOKENS if is_teacher else 200,
        response_schema=REWRITE_SCHEMA if is_teacher else JUDGE_SCHEMA,
        local_only=trace.local_only,
    )


def _why_none(result: GenerateResult | CallRefusedError) -> RewriteOutcome | None:
    if isinstance(result, LocalOnlyError):
        return RewriteOutcome.STAYS_HERE
    if isinstance(result, TextTooLongError):
        return RewriteOutcome.TOO_LONG
    is_whole = isinstance(result, GenerateResult) and result.status is ResultStatus.COMPLETE
    return None if is_whole else RewriteOutcome.NO_ANSWER


def _record(provenance: Provenance) -> dict[str, Any]:
    return asdict(
        TeacherRecord(
            model_id=provenance.model_id,
            provider=provenance.provider,
            terms_version=provenance.terms_version,
            prompt_version=provenance.prompt_version,
            approver=provenance.approved_by,
            model_version=provenance.model_version,
            terms_name=provenance.terms_name,
            approval_id=provenance.approval_id,
        )
    )


def _question(
    project_id: str, decision: LicenceDecision, purpose: Purpose, steps: int
) -> GateRequest:
    """What a person decides (REG-4). One yes is for one model, one purpose and the terms of
    today, in the whole project, so the subject has no more than that."""
    model_id = decision.model_id
    does = "write" if purpose is Purpose.TEACHER else "judge"
    work = "Better answers to stored requests" if does == "write" else "Compare better answers"
    return GateRequest(
        kind=GateKind.TEACHER,
        project_id=project_id,
        title=f"Let {model_id} {does} training data",
        subjects=(
            GateSubject(
                type="model",
                id=model_id,
                name=model_id,
                version=f"{purpose.value}, terms {decision.terms_version or 'unknown'}",
            ),
        ),
        evidence=(
            GateEvidence(
                label="Licence",
                value=decision.reason,
                is_ok=decision.allowed,
                screen_path=f"/catalogue/models/{model_id}",
            ),
            GateEvidence(label="First work", value=work),
            GateEvidence(label="Steps of this work", value=f"{steps:,}"),
        ),
        screen_path=f"/traces?project={project_id}",
    )
