"""Long work with a model that can stop at any moment and go on later.

A run is a list of steps, for example one for each passage. The result of a step and its
"done" mark are saved in the same write, so a step is never done twice, whatever happens in
between. The model is asked outside of any write.

What stops a run:

| What happens | The run is then |
| --- | --- |
| The user pauses it, or the app closes | `paused`, or it goes on at the next start |
| The budget, a rule for outgoing data, or a wrong password says no | `paused`, with the reason |
| The service gives no answer for a long time | `paused`, after it waited |
| The licence gate says no | `failed`, with the reason. It can go on after an approval |
| The dataset version was frozen or deleted | `failed` |
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from itertools import batched
from typing import TYPE_CHECKING, Any, Protocol

from sqlalchemy import func, insert, select, update
from sqlalchemy.orm import Session

from nx_engine.contracts import projects
from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.datasets import TOPIC_RUN_ENDED, DatasetsError, VersionState
from nx_engine.contracts.llm import (
    CallRefusedError,
    CancelToken,
    GenerateRequest,
    GenerateResult,
    LicenceRefusedError,
    Llm,
    ModelNotReadyError,
    ResultStatus,
    TextTooLongError,
)
from nx_engine.contracts.security import AuditResult
from nx_engine.core import events
from nx_engine.core.ids import new_id
from nx_engine.modules.datasets.models import (
    DatasetRecord,
    RunItemRecord,
    RunRecord,
    VersionRecord,
)

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService

log = logging.getLogger(__name__)

# How many steps are read and handed to the model client at once (proposed).
BATCH = 64
# How long to wait when the service does not answer, in seconds, before each new try (proposed).
WAITS = (5.0, 15.0, 60.0, 300.0, 900.0)
# A step that fails this often while others work is given up (proposed).
TRIES = 3
# A time estimate needs this many finished steps (proposed).
ENOUGH_FOR_ESTIMATE = 20
# The code of `llm` for a service that the app cannot reach, for example without a network.
_NO_CONNECTION = "no_connection"
# Answers of a service that do not get better by waiting.
_NEEDS_A_PERSON = {400, 401, 402, 403, 404}


class RunState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


ACTIVE = (RunState.QUEUED, RunState.RUNNING)
CAN_GO_ON = (RunState.PAUSED, RunState.FAILED)
_RESULT = {RunState.FAILED: AuditResult.FAILED, RunState.CANCELLED: AuditResult.CANCELLED}


class RunKind(StrEnum):
    PAIRS = "pairs"
    SUPPORT = "support"
    WORSE = "worse_answers"
    MADE_UP = "made_up"
    UNANSWERED = "unanswered"
    REFUSALS = "refusals"
    COMPARE = "compare"


WORK = {
    RunKind.PAIRS: "Writing questions and answers",
    RunKind.SUPPORT: "Checking answers",
    RunKind.WORSE: "Writing worse answers",
    RunKind.MADE_UP: "Making up rows for thin categories",
    RunKind.UNANSWERED: "Writing questions without an answer in the documents",
    RunKind.REFUSALS: "Writing messages to refuse",
    RunKind.COMPARE: "Comparing answers",
}
# A paused run goes on later, so it has not ended for the run log.
_OUTCOME = {
    RunState.SUCCEEDED: projects.Outcome.SUCCEEDED,
    RunState.FAILED: projects.Outcome.FAILED,
    RunState.CANCELLED: projects.Outcome.CANCELLED,
}


class RunNotFoundError(DatasetsError):
    code = "datasets.run_not_found"
    status = 404


class RunNotPossibleError(DatasetsError):
    code = "datasets.run_not_possible"
    status = 409


@dataclass(frozen=True, slots=True, kw_only=True)
class Run:
    """The state of a run, for its screen."""

    id: str
    version_id: str
    kind: RunKind
    state: RunState
    settings: dict[str, Any]
    model_id: str
    prompt_version: str
    total: int
    done: int
    made: int
    empty: int
    failed: int
    input_tokens: int
    output_tokens: int
    cost_micros: int
    currency: str | None
    unpriced_calls: int
    reason: str | None
    next_step: str | None
    created_by: str
    created_at: datetime
    finished_at: datetime | None
    milliseconds: int

    @property
    def seconds_left(self) -> int | None:
        """None as long as there is not enough to go by."""
        if self.done < ENOUGH_FOR_ESTIMATE or self.state not in ACTIVE:
            return None
        return round(self.milliseconds / self.done * (self.total - self.done) / 1000)


@dataclass(frozen=True, slots=True, kw_only=True)
class Step:
    position: int
    target: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Outcome:
    """How a step ended. `made` counts what came out of it."""

    made: int = 0
    # Why nothing came out of it. None when that is a good result, such as a thin passage.
    failure: str | None = None
    # What else to save, in the same write.
    write: Callable[[Session], None] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Job:
    """What a task needs to know about its run."""

    run_id: str
    run_key: int
    version_id: str
    version_key: int
    project_id: str
    line_id: str | None
    settings: dict[str, Any]
    model_id: str


class Task(Protocol):
    """One kind of run. It makes the requests and saves the answers."""

    purpose: Purpose
    prompt_version: str

    def ask(self, job: Job, steps: Sequence[Step]) -> Sequence[GenerateRequest | Outcome]:
        """One request for each step, or the outcome when no model is needed."""
        ...

    def save(self, session: Session, job: Job, step: Step, result: GenerateResult) -> Outcome:
        """Save the answer to a step, in the given session."""
        ...

    def fail(self, job: Job, step: Step, words: str) -> Outcome:
        """The outcome of a step that got no usable answer, for the reason in `words`."""
        ...

    def finish(self, job: Job) -> None:
        """Called when the run stops for whatever reason, after its last save."""
        ...


@dataclass(slots=True)
class _Live:
    """A run that a thread works on now."""

    cancel: CancelToken = field(default_factory=CancelToken)
    thread: threading.Thread | None = None
    # The state to leave behind when the work was cancelled from outside.
    leave_as: RunState = RunState.PAUSED


class _Stop(Exception):
    """Ends the work, with the state and the reason that the user sees."""

    def __init__(self, state: RunState, reason: str, next_step: str) -> None:
        super().__init__(reason)
        self.state, self.reason, self.next_step = state, reason, next_step


@dataclass(frozen=True, slots=True)
class _Trouble:
    """A step without an answer, to try again."""

    step: Step
    words: str
    """What the model or the service said."""
    wait: float | None = None
    """The seconds that it asked us to wait, if it did."""
    no_connection: bool = False


class Runs:
    def __init__(self, datasets: DatasetsService, llm: Callable[[], Llm]) -> None:
        self._datasets = datasets
        self._llm = llm
        self._tasks: dict[RunKind, Task] = {}
        self._live: dict[str, _Live] = {}
        self._lock = threading.Lock()
        self.waits: tuple[float, ...] = WAITS

    def register(self, kind: RunKind, task: Task) -> None:
        self._tasks[kind] = task

    # What the screens call

    def start(
        self, version_id: str, kind: RunKind, settings: dict[str, Any], targets: Sequence[str]
    ) -> Run:
        """Save a run with its steps, and begin. Raises GateOpenError while a person still has to
        say yes to this model."""
        if not targets:
            raise RunNotPossibleError(
                "There is nothing to do for this run.", next_step="Choose something else."
            )
        if settings.get("model_id"):
            self._datasets.require_teacher(
                version_id,
                settings["model_id"],
                self._tasks[kind].purpose,
                WORK[kind],
                len(targets),
            )
        run_id = new_id()
        with self._datasets.session() as session:
            version, dataset = self._datasets.find_draft(session, version_id)
            busy = self.active(session, version.key)
            if busy is not None:
                raise RunNotPossibleError(
                    "Another run works on this version already.",
                    next_step="Wait until it is done, or cancel it.",
                )
            run = RunRecord(
                id=run_id,
                version_key=version.key,
                kind=kind.value,
                state=RunState.QUEUED.value,
                settings=json.dumps(settings, ensure_ascii=False, sort_keys=True),
                model_id=settings.get("model_id") or "",
                prompt_version=self._tasks[kind].prompt_version,
                total=len(targets),
                created_by=self._datasets.user(),
                created_at=self._datasets.now(),
            )
            session.add(run)
            session.flush()
            for part in batched(enumerate(targets), 5000):
                session.execute(
                    insert(RunItemRecord),
                    [
                        {"run_key": run.key, "position": i, "target": target, "state": "open"}
                        for i, target in part
                    ],
                )
            self._datasets.audit.record(
                "datasets.run_started",
                "dataset_run",
                run_id,
                {
                    "kind": kind.value,
                    "version_id": version_id,
                    "model_id": run.model_id,
                    "steps": len(targets),
                },
                result=AuditResult.STARTED,
                project_id=dataset.project_id,
                session=session,
            )
            self._datasets.log_work(
                version, dataset, WORK[kind], projects.Outcome.STARTED, run_id=run_id
            )
        self._begin(run_id)
        return self.get(run_id)

    def get(self, run_id: str) -> Run:
        with self._datasets.reading() as session:
            return self._view(session, self._find(session, run_id))

    def of_version(self, version_id: str) -> list[Run]:
        """The runs of a version, newest first."""
        with self._datasets.reading() as session:
            version, _ = self._datasets.find(session, version_id)
            return [
                self._view(session, run)
                for run in session.scalars(
                    select(RunRecord)
                    .where(RunRecord.version_key == version.key)
                    .order_by(RunRecord.key.desc())
                )
            ]

    def failures(self, run_id: str, *, limit: int = 100) -> list[tuple[str, str]]:
        """The steps that gave nothing because something went wrong, with the reason."""
        with self._datasets.reading() as session:
            run = self._find(session, run_id)
            found = session.execute(
                select(RunItemRecord.target, RunItemRecord.reason)
                .where(RunItemRecord.run_key == run.key, RunItemRecord.state == "failed")
                .order_by(RunItemRecord.position)
                .limit(limit)
            )
            return [(target, reason or "") for target, reason in found]

    def pause(self, run_id: str) -> Run:
        """Stop after the calls that are under way. What is done stays."""
        return self._interrupt(run_id, RunState.PAUSED)

    def cancel(self, run_id: str) -> Run:
        """Stop for good. What is done stays."""
        return self._interrupt(run_id, RunState.CANCELLED)

    def resume(self, run_id: str) -> Run:
        """Go on where the run stopped."""
        with self._datasets.session() as session:
            run = self._find(session, run_id)
            if run.state in ACTIVE:
                return self._view(session, run)
            if run.state not in CAN_GO_ON:
                raise RunNotPossibleError(
                    "This run has ended.", next_step="Start a new run instead."
                )
            version = session.get_one(VersionRecord, run.version_key)
            self._datasets.find_draft(session, version.id)
            if self.active(session, run.version_key) is not None:
                raise RunNotPossibleError(
                    "Another run works on this version already.",
                    next_step="Wait until it is done, or cancel it.",
                )
            run.state = RunState.QUEUED.value
            run.reason = run.next_step = run.finished_at = None
            self._note(session, run, "resumed", AuditResult.STARTED)
        self._begin(run_id)
        return self.get(run_id)

    def wait(self, run_id: str, seconds: float = 60) -> Run:
        """Wait until nothing works on a run any more. For tests and for a clean stop."""
        with self._lock:
            live = self._live.get(run_id)
        if live is not None and live.thread is not None:
            live.thread.join(seconds)
        return self.get(run_id)

    # Start and stop of the app

    def go_on(self) -> None:
        """Continue the runs that the last stop of the app interrupted."""
        with self._datasets.reading() as session:
            waiting = session.scalars(
                select(RunRecord.id)
                .where(RunRecord.state.in_([s.value for s in ACTIVE]))
                .order_by(RunRecord.key)
            ).all()
        for run_id in waiting:
            self._begin(run_id)

    def stop(self, seconds: float = 10) -> None:
        """Interrupt all work because the app closes. It goes on at the next start."""
        with self._lock:
            working = list(self._live.values())
        for live in working:
            live.leave_as = RunState.QUEUED
            live.cancel.cancel()
        for live in working:
            if live.thread is not None:
                live.thread.join(seconds)

    # Inside

    @staticmethod
    def active(session: Session, version_key: int) -> str | None:
        """The ID of the run that works on a version now."""
        return session.scalar(
            select(RunRecord.id).where(
                RunRecord.version_key == version_key,
                RunRecord.state.in_([s.value for s in ACTIVE]),
            )
        )

    @staticmethod
    def _find(session: Session, run_id: str) -> RunRecord:
        run = session.scalar(select(RunRecord).where(RunRecord.id == run_id))
        if run is None:
            raise RunNotFoundError(
                "This run is not there.", next_step="Go back to the dataset version."
            )
        return run

    @staticmethod
    def _view(session: Session, run: RunRecord) -> Run:
        version_id = session.scalar(
            select(VersionRecord.id).where(VersionRecord.key == run.version_key)
        )
        return Run(
            id=run.id,
            version_id=version_id or "",
            kind=RunKind(run.kind),
            state=RunState(run.state),
            settings=json.loads(run.settings),
            model_id=run.model_id,
            prompt_version=run.prompt_version,
            total=run.total,
            done=run.done,
            made=run.made,
            empty=run.empty,
            failed=run.failed,
            input_tokens=run.input_tokens,
            output_tokens=run.output_tokens,
            cost_micros=run.cost_micros,
            currency=run.currency,
            unpriced_calls=run.unpriced_calls,
            reason=run.reason,
            next_step=run.next_step,
            created_by=run.created_by,
            created_at=run.created_at,
            finished_at=run.finished_at,
            milliseconds=run.milliseconds,
        )

    def _interrupt(self, run_id: str, state: RunState) -> Run:
        with self._lock:
            live = self._live.get(run_id)
            if live is not None:
                live.leave_as = state
        if live is not None:
            live.cancel.cancel()
            return self.wait(run_id, 10)
        with self._datasets.session() as session:
            run = self._find(session, run_id)
            if run.state in ACTIVE or (state is RunState.CANCELLED and run.state in CAN_GO_ON):
                run.state = state.value
                run.finished_at = self._datasets.now()
                self._note(session, run, state.value, _RESULT.get(state, AuditResult.SUCCEEDED))
                self._tell(session, run)
            return self._view(session, run)

    def _begin(self, run_id: str) -> None:
        live = _Live()
        with self._lock:
            if run_id in self._live:
                return
            self._live[run_id] = live
        live.thread = threading.Thread(
            target=self._work, args=(run_id, live), name=f"datasets-run-{run_id}", daemon=True
        )
        live.thread.start()

    def _work(self, run_id: str, live: _Live) -> None:
        """Runs in its own thread. Whatever goes wrong here ends up as a state of the run."""
        state, reason, next_step = RunState.SUCCEEDED, None, None
        job: Job | None = None
        try:
            job, task = self._open(run_id)
            self._steps(job, task, live)
            if live.cancel.cancelled:
                state = live.leave_as
        except _Stop as stop:
            state, reason, next_step = stop.state, stop.reason, stop.next_step
        except DatasetsError as error:
            state, reason, next_step = RunState.FAILED, error.detail, error.next_step
        except Exception:
            log.exception("A run of datasets stopped because of an error.")
            state = RunState.FAILED
            reason = "Something went wrong inside the app."
            next_step = "Go on with the run. If it stops again, send the log to support."
        try:
            if job is not None:
                with suppress(DatasetsError):
                    self._tasks[self._kind(job)].finish(job)
            self._close(run_id, state, reason, next_step)
        except Exception:
            # For example a full disk. The next start of the app picks the run up again.
            log.exception("The end of a run could not be saved.")
        finally:
            with self._lock:
                self._live.pop(run_id, None)
        if job is not None:
            self._datasets.support.check_waiting(job.version_id)

    def _kind(self, job: Job) -> RunKind:
        with self._datasets.reading() as session:
            return RunKind(session.get_one(RunRecord, job.run_key).kind)

    def _open(self, run_id: str) -> tuple[Job, Task]:
        with self._datasets.session() as session:
            run = self._find(session, run_id)
            run.state = RunState.RUNNING.value
            version, dataset = self._find_place(session, run.version_key)
            job = Job(
                run_id=run.id,
                run_key=run.key,
                version_id=version.id,
                version_key=version.key,
                project_id=dataset.project_id,
                line_id=dataset.line_id,
                settings=json.loads(run.settings),
                model_id=run.model_id,
            )
            return job, self._tasks[RunKind(run.kind)]

    @staticmethod
    def _find_place(session: Session, version_key: int) -> tuple[VersionRecord, DatasetRecord]:
        version = session.get_one(VersionRecord, version_key)
        return version, session.get_one(DatasetRecord, version.dataset_id)

    def _close(
        self,
        run_id: str,
        state: RunState,
        reason: str | None,
        next_step: str | None,
    ) -> None:
        with self._datasets.session() as session:
            run = self._find(session, run_id)
            run.state = state.value
            run.reason, run.next_step = reason, next_step
            if state is RunState.QUEUED:
                return
            run.finished_at = self._datasets.now()
            self._note(
                session,
                run,
                state.value,
                _RESULT.get(state, AuditResult.SUCCEEDED),
            )
            self._tell(session, run)

    def _tell(self, session: Session, run: RunRecord) -> None:
        """Let the run log, other modules and the screens know that a run ended."""
        version, dataset = self._find_place(session, run.version_key)
        outcome = _OUTCOME.get(RunState(run.state))
        if outcome is not None:
            what = WORK[RunKind(run.kind)]
            self._datasets.log_work(
                version, dataset, what, outcome, run_id=run.id, reason=run.reason
            )
        events.publish(
            TOPIC_RUN_ENDED,
            {
                "run_id": run.id,
                "version_id": version.id,
                "kind": run.kind,
                "state": run.state,
            },
        )

    def _note(self, session: Session, run: RunRecord, what: str, result: AuditResult) -> None:
        _, dataset = self._find_place(session, run.version_key)
        self._datasets.audit.record(
            f"datasets.run_{what}",
            "dataset_run",
            run.id,
            {"done": run.done, "steps": run.total, "made": run.made, "failed": run.failed},
            result=result,
            project_id=dataset.project_id,
            session=session,
        )

    def _steps(self, job: Job, task: Task, live: _Live) -> None:
        tries: dict[int, int] = {}
        silent = 0
        clock = time.monotonic()
        while not live.cancel.cancelled:
            with self._datasets.reading() as session:
                steps = [
                    Step(position=position, target=target)
                    for position, target in session.execute(
                        select(RunItemRecord.position, RunItemRecord.target)
                        .where(RunItemRecord.run_key == job.run_key, RunItemRecord.state == "open")
                        .order_by(RunItemRecord.position)
                        .limit(BATCH)
                    )
                ]
            if not steps:
                return
            asked = task.ask(job, steps)
            answered = 0
            for step, ready in zip(steps, asked, strict=True):
                if isinstance(ready, Outcome):
                    self._save(job, step, ready, None)
                    answered += 1
            open_steps = [
                (step, request)
                for step, request in zip(steps, asked, strict=True)
                if isinstance(request, GenerateRequest)
            ]
            trouble = self._ask_all(job, task, live, open_steps)
            answered += len(open_steps) - len(trouble)
            clock = self._add_time(job, clock)
            if silent and (answered or not trouble):
                self._say_why_it_waits(job, None, 0)
                silent = 0
            if live.cancel.cancelled or not trouble:
                continue
            # Without a connection, no step has a problem of its own.
            away = next((it.words for it in trouble if it.no_connection), None)
            words = away or trouble[0].words
            if away is None and (answered or all(it.step.position in tries for it in trouble)):
                # The service works, or it did when these steps failed before. So they have a
                # problem of their own.
                if silent:
                    self._say_why_it_waits(job, None, 0)
                    silent = 0
                for it in trouble:
                    if it.wait is not None:
                        continue
                    position = it.step.position
                    tries[position] = tries.get(position, 0) + 1
                    if tries[position] >= TRIES:
                        self._save(job, it.step, task.fail(job, it.step, it.words), None)
                seconds = self.waits[0]
            else:
                if silent >= len(self.waits):
                    raise _Stop(
                        RunState.PAUSED,
                        f"The model has given no answer for a long time. {words}",
                        "Check that it runs, then go on with this run.",
                    )
                seconds = self.waits[silent]
                silent += 1
            seconds = max([seconds, *(it.wait for it in trouble if it.wait is not None)])
            if silent:
                self._say_why_it_waits(job, words, seconds)
            live.cancel.wait(seconds)
            clock = time.monotonic()

    def _say_why_it_waits(self, job: Job, words: str | None, seconds: float) -> None:
        """The user sees it at the run while the app waits, for example when the network is off."""
        span = f"{seconds:.0f} seconds" if seconds < 120 else f"{seconds / 60:.0f} minutes"
        next_step = f"The app tries again in {span}. Nothing that was done is lost."
        with self._datasets.session() as session:
            session.execute(
                update(RunRecord)
                .where(RunRecord.key == job.run_key)
                .values(reason=words, next_step=next_step if words else None)
                .execution_options(synchronize_session=False)
            )

    def _add_time(self, job: Job, since: float) -> float:
        """Keep the working time up to date for the estimate. Returns the time now."""
        now = time.monotonic()
        with self._datasets.session() as session:
            session.execute(
                update(RunRecord)
                .where(RunRecord.key == job.run_key)
                .values(milliseconds=RunRecord.milliseconds + round((now - since) * 1000))
                .execution_options(synchronize_session=False)
            )
        return now

    def _ask_all(
        self,
        job: Job,
        task: Task,
        live: _Live,
        steps: Sequence[tuple[Step, GenerateRequest]],
    ) -> list[_Trouble]:
        """Ask the model for each step and save what comes. Returns the steps to try again."""
        trouble: list[_Trouble] = []
        stop: _Stop | None = None
        if not steps:
            return trouble
        # Its own token, so that a refusal ends the other calls but not the whole run object.
        batch = CancelToken()
        undo = live.cancel.on_cancel(batch.cancel)
        try:
            for index, answer in self._llm().generate_many(
                [request for _, request in steps], task.purpose, cancel=batch
            ):
                step = steps[index][0]
                if isinstance(answer, CallRefusedError):
                    if isinstance(answer, TextTooLongError):
                        self._save(job, step, task.fail(job, step, answer.detail), None)
                    elif isinstance(answer, ModelNotReadyError):
                        trouble.append(_Trouble(step, answer.detail, answer.retry_after_seconds))
                    elif stop is None:
                        gate = isinstance(answer, LicenceRefusedError)
                        state = RunState.FAILED if gate else RunState.PAUSED
                        stop = _Stop(state, answer.detail, answer.next_step)
                        batch.cancel()
                    continue
                match answer.status:
                    case ResultStatus.COMPLETE:
                        self._save(job, step, None, answer, task)
                    case ResultStatus.CANCELLED:
                        trouble.append(_Trouble(step, "", 0.0))
                    case ResultStatus.ERROR:
                        error = answer.error
                        words = "The service failed." if error is None else error.detail
                        self._note_use(job, answer)
                        gone = error is not None and error.code == _NO_CONNECTION
                        trouble.append(_Trouble(step, words, no_connection=gone))
                        if error is not None and error.http_status in _NEEDS_A_PERSON:
                            stop = stop or _Stop(RunState.PAUSED, words, error.next_step)
                            batch.cancel()
                    case _:
                        self._save(job, step, task.fail(job, step, words_for(answer)), answer)
        finally:
            undo()
        if stop is not None:
            raise stop
        return trouble

    def _note_use(self, job: Job, result: GenerateResult) -> None:
        with self._datasets.session() as session:
            self._count(session, job, result)

    @staticmethod
    def _count(session: Session, job: Job, result: GenerateResult | None, **more: Any) -> None:
        if result is not None:
            more["input_tokens"] = RunRecord.input_tokens + result.usage.input_tokens
            more["output_tokens"] = RunRecord.output_tokens + result.usage.output_tokens
            if result.cost_micros is None:
                more["unpriced_calls"] = RunRecord.unpriced_calls + 1
            else:
                more["cost_micros"] = RunRecord.cost_micros + result.cost_micros
                more["currency"] = func.coalesce(RunRecord.currency, result.currency)
        session.execute(
            update(RunRecord)
            .where(RunRecord.key == job.run_key)
            .values(**more)
            .execution_options(synchronize_session=False)
        )

    def _save(
        self,
        job: Job,
        step: Step,
        outcome: Outcome | None,
        result: GenerateResult | None,
        task: Task | None = None,
    ) -> None:
        """Save what a step gave, and that it is done, in one write."""
        with self._datasets.session() as session:
            version, _ = self._datasets.find(session, job.version_id)
            if version.state != VersionState.DRAFT:
                raise _Stop(
                    RunState.FAILED,
                    "The version was frozen while the run was working.",
                    "Start a new draft and a new run.",
                )
            item = session.get_one(RunItemRecord, (job.run_key, step.position))
            if item.state != "open":
                return
            if outcome is None:
                if task is None or result is None:
                    raise ValueError("A step without an outcome needs a task and a result.")
                outcome = task.save(session, job, step, result)
            if outcome.write is not None:
                outcome.write(session)
            if outcome.failure is not None:
                item.state = "failed"
            else:
                item.state = "done" if outcome.made else "empty"
            item.made, item.reason = outcome.made, outcome.failure
            self._count(
                session,
                job,
                result,
                done=RunRecord.done + 1,
                made=RunRecord.made + outcome.made,
                empty=RunRecord.empty + int(item.state == "empty"),
                failed=RunRecord.failed + int(item.state == "failed"),
            )


WORDS = {
    ResultStatus.CUT: "The answer was longer than the limit, so its end was missing.",
    ResultStatus.EMPTY: "The model gave an empty answer.",
    ResultStatus.INVALID: "The answer did not have the asked form, also after new tries.",
    ResultStatus.REFUSED: "The model declined to answer this text.",
}


def words_for(result: GenerateResult) -> str:
    """Why a result holds no answer."""
    if result.error is not None and result.error.detail:
        return result.error.detail
    return WORDS.get(result.status, "The service failed.")
