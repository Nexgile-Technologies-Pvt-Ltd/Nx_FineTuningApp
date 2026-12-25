"""What `training` does: it starts runs, follows them, and keeps what came out.

The parts it needs answer for themselves: `catalogue` says whether a model may be used,
`datasets` whether a version may be trained on, `compute` starts the worker, and `cost` holds
the money. This module prepares the run folder and reads what the worker wrote.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from nx_engine import __version__
from nx_engine.contracts.catalogue import Catalogue, Purpose
from nx_engine.contracts.compute import (
    LOCAL_TARGET_ID,
    Compute,
    ComputeRun,
    Override,
)
from nx_engine.contracts.cost import (
    THIS_COMPUTER,
    BudgetRefusedError,
    Cost,
    CostEntry,
    CostSource,
    SourceKind,
)
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.fit import Fit, RunKind
from nx_engine.contracts.pricing import GpuUsage
from nx_engine.contracts.projects import LineEvent, Outcome, Projects, Trigger, TriggerKind
from nx_engine.contracts.projects import Stage as LineStage
from nx_engine.contracts.security import AuditCategory, AuditResult, Security
from nx_engine.contracts.training import (
    Difference,
    EndEvent,
    EndState,
    Event,
    EventReader,
    ResultFile,
    Run,
    RunFolder,
    RunNotFoundError,
    RunRecord,
    RunSpec,
    RunState,
    RunStateError,
    StartEvent,
    TargetKind,
    Training,
    TrainingError,
    compare_environments,
    dump_run_file,
    file_digest,
    load_run_file,
    read_record,
)
from nx_engine.core import db, registry
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now

from .choices import LaunchChoices
from .line import TrainingOfALine
from .models import LaunchRow, RunRow
from .plan import Planner, check_target, problem_of, scope_of, upper_amount
from .prepare import prepare_run_folder

log = logging.getLogger(__name__)

FINAL = frozenset({RunState.SUCCEEDED, RunState.FAILED, RunState.CANCELLED})
RESULT_NAMES = ("adapter_model.safetensors", "adapters.safetensors", "adapter_config.json")
OPEN_LOGS = 8
"""Event files that are kept read in memory, for the screens that follow a run."""


def create() -> Training:
    """Return the implementation of this module's contract. The registry calls this once."""
    return TrainingService(folder=lambda: db.current().path.parent / "runs")


def start() -> None:
    """The engine calls this when the workspace is open."""
    training = service()
    registry.get(Projects).register(
        TrainingOfALine(lambda line_id: training.rows(line_id=line_id), training.folder)
    )


def service() -> TrainingService:
    """The real service, for the routes of this module. They need more than the contract."""
    found = registry.get(Training)
    if not isinstance(found, TrainingService):
        raise TypeError("the routes of `training` need the real module")
    return found


class TrainingService:
    def __init__(self, *, folder: Callable[[], Path]) -> None:
        self._folder = folder
        self._logs: OrderedDict[str, _EventLog] = OrderedDict()
        self._lock = threading.RLock()

    # The other modules. Asked for when they are needed, because they can start later.

    @property
    def _catalogue(self) -> Catalogue:
        return registry.get(Catalogue)

    @property
    def _compute(self) -> Compute:
        return registry.get(Compute)

    @property
    def _cost(self) -> Cost:
        return registry.get(Cost)

    @property
    def _datasets(self) -> Datasets:
        return registry.get(Datasets)

    @property
    def _projects(self) -> Projects:
        return registry.get(Projects)

    @property
    def _security(self) -> Security:
        return registry.get(Security)

    @property
    def planner(self) -> Planner:
        return Planner(
            catalogue=self._catalogue,
            compute=self._compute,
            cost=self._cost,
            datasets=self._datasets,
            fit=registry.get(Fit),
        )

    def folder(self, run_id: str) -> RunFolder:
        return RunFolder(self._folder() / run_id)

    # --- start ------------------------------------------------------------------------

    def launch(self, run_spec: RunSpec, *, project_id: str, line_id: str) -> Run:
        """Start one run from a run file."""
        self._check_line(project_id, line_id)
        run_id = self._add_run(run_spec, project_id=project_id, line_id=line_id)
        problem = self._start(run_id, override=None)
        if problem is not None:
            raise problem
        return self.get_run(run_id)

    def launch_file(self, run_file: str, *, project_id: str, line_id: str) -> Run:
        """Start one run from the text of a run file. When an earlier run used the same file,
        the new one points to it, so that differences between the two can be listed."""
        return self.launch(load_run_file(run_file), project_id=project_id, line_id=line_id)

    def launch_candidates(
        self, choices: LaunchChoices, confirmed: Sequence[str], *, actor: str
    ) -> tuple[str, list[Run]]:
        """Start the candidates whose run files were confirmed. `confirmed` holds the digests
        that the plan showed. One that cannot start does not stop the others."""
        self._check_line(choices.project_id, choices.line_id)
        plan = self.planner.plan(choices)
        known = {candidate.digest for candidate in plan.candidates if candidate.digest}
        if not confirmed or not set(confirmed) <= known:
            raise TrainingError(
                "The plan has changed since you confirmed it, for example because a model or a "
                "dataset was updated. Nothing was started.",
                code="training.plan_conflict",
                status=409,
                next_step="Look at the new plan, then confirm it again.",
            )
        launch_id = new_id()
        left_out = [
            {
                "model_id": candidate.model_id,
                "model_name": candidate.model_name,
                "code": candidate.problems[0].code if candidate.problems else "not_confirmed",
                "reason": candidate.problems[0].detail
                if candidate.problems
                else "You left this candidate out.",
            }
            for candidate in plan.candidates
            if not candidate.can_start or candidate.digest not in confirmed
        ]
        chosen = [
            (candidate, planned)
            for candidate, planned in zip(choices.candidates, plan.candidates, strict=True)
            if planned.can_start and planned.digest in confirmed
        ]
        if not chosen:
            raise TrainingError(
                "None of the confirmed candidates can start.",
                code="training.nothing_to_start",
                next_step="Look at the plan. It says for each candidate what is in the way.",
            )
        with db.session() as session:
            session.add(
                LaunchRow(
                    id=launch_id,
                    project_id=choices.project_id,
                    line_id=choices.line_id,
                    name=choices.name,
                    created_at=utc_now(),
                    left_out=left_out,
                )
            )
        run_ids = []
        for candidate, planned in chosen:
            run_ids.append(
                self._add_run(
                    load_run_file(planned.run_file or ""),
                    project_id=choices.project_id,
                    line_id=choices.line_id,
                    launch_id=launch_id,
                    target_id=choices.target_id,
                )
            )
            override = (
                Override(reason=candidate.override_reason, actor=actor)
                if candidate.override_reason
                else None
            )
            amount = (planned.cost_high_micros, planned.currency)
            # A problem is kept with the run, and the next candidate still starts.
            self._start(run_ids[-1], override=override, amount=amount)
        return launch_id, [self.get_run(run_id) for run_id in run_ids]

    def repeat(self, run_id: str) -> Run:
        """Start a run again from its own file."""
        row = self.row(run_id)
        spec = load_run_file(row.run_file)
        self._check_line(row.project_id, row.line_id)
        new = self._add_run(
            spec, project_id=row.project_id, line_id=row.line_id, repeats_run_id=run_id
        )
        problem = self._start(new, override=None)
        if problem is not None:
            raise problem
        return self.get_run(new)

    def _check_line(self, project_id: str, line_id: str) -> None:
        line = self._projects.require_writable(line_id)
        if line.project_id != project_id:
            raise TrainingError(
                "This model line belongs to another project.",
                code="training.line_of_another_project",
                next_step="Open the model line from its own project, and start the run there.",
            )
        registry.get(Fit).may_start(line_id, RunKind.TUNE).require()

    def _add_run(
        self,
        spec: RunSpec,
        *,
        project_id: str,
        line_id: str,
        launch_id: str | None = None,
        target_id: str | None = None,
        repeats_run_id: str | None = None,
    ) -> str:
        run_id = new_id()
        try:
            model_name = self._catalogue.get_model(spec.base_model.id).name
        except Exception as error:
            if problem_of(error) is None:
                raise
            model_name = spec.base_model.id
        with db.session() as session:
            if repeats_run_id is None:
                repeats_run_id = session.scalar(
                    sa.select(RunRow.id)
                    .where(RunRow.digest == spec.digest, RunRow.project_id == project_id)
                    .order_by(RunRow.id.desc())
                    .limit(1)
                )
            session.add(
                RunRow(
                    id=run_id,
                    launch_id=launch_id,
                    project_id=project_id,
                    line_id=line_id,
                    name=spec.name,
                    model_id=spec.base_model.id,
                    model_name=model_name,
                    run_file=dump_run_file(spec),
                    digest=spec.digest,
                    state=RunState.QUEUED.value,
                    target_id=target_id or spec.target.id or LOCAL_TARGET_ID,
                    repeats_run_id=repeats_run_id,
                    created_at=utc_now(),
                )
            )
            self._security.audit.record(
                "training.run_started",
                "run",
                run_id,
                {
                    "model": spec.base_model.id,
                    "run_file_digest": spec.digest,
                    "dataset_version": spec.stages[0].dataset.version_id,
                },
                category=AuditCategory.JOB,
                result=AuditResult.STARTED,
                project_id=project_id,
                session=session,
            )
        self._log_line(line_id, run_id, Outcome.STARTED, f"Training of {model_name} started.", None)
        return run_id

    def _start(
        self,
        run_id: str,
        *,
        override: Override | None,
        amount: tuple[int | None, str | None] = (None, None),
    ) -> Exception | None:
        """Checks everything once more, prepares the folder and hands the run to `compute`.
        A problem ends the run with its reason, and is returned."""
        row = self.row(run_id)
        spec = load_run_file(row.run_file)
        reservation: str | None = None
        try:
            decision = self._catalogue.licence_check(
                spec.base_model.id,
                Purpose.BASE,
                project_id=row.project_id,
                line_id=row.line_id,
                job_id=run_id,
            )
            if not decision.allowed:
                raise TrainingError(
                    decision.reason,
                    code=f"catalogue.{decision.code.value}",
                    next_step=decision.next_step,
                )
            model = self._catalogue.local_files(spec.base_model.id)
            check_target(spec, self._catalogue.get_model(spec.base_model.id), model.folder)
            if model.revision != spec.base_model.commit:
                raise TrainingError(
                    f"The files of {row.model_name} on this computer are not of the commit that "
                    "the run file names.",
                    code="training.model_commit_conflict",
                    status=409,
                    next_step="Download this commit of the model, or start a new run with the "
                    "files that are here.",
                )
            held = self._cost.reserve(
                scope_of(row.project_id, row.line_id, run_id),
                upper_amount(*amount, self.planner.target(row.target_id)),
                key=run_id,
                model=spec.base_model.id,
            )
            if not held.decision.allowed:
                raise BudgetRefusedError(held.decision)
            reservation = held.id
            folder = self.folder(run_id)
            inputs = prepare_run_folder(
                folder,
                spec,
                self._datasets,
                code_version=__version__,
                base_weights_digest=model.weights_digest,
            )
            for stage in spec.stages:
                self._datasets.record_use(
                    stage.dataset.version_id, user_kind="run", user_id=run_id, user_name=row.name
                )
            self._change(
                run_id,
                sample=inputs.sample,
                base_weights_digest=inputs.base_weights_digest,
                reservation_id=reservation,
            )
            self._compute.submit(
                spec.model_dump(mode="json", by_alias=True),
                row.target_id,
                run_id=run_id,
                run_dir=folder.path,
                model_dir=model.folder,
                override=override,
            )
        except Exception as error:
            problem = problem_of(error)
            self._end(
                run_id,
                RunState.FAILED,
                code=problem.code if problem else "training.not_started",
                reason=problem.detail if problem else "The run could not be prepared.",
                next_step=problem.next_step if problem else "Try again. The app log has details.",
            )
            if problem is None:
                log.exception("run %s could not be started", run_id)
            return error
        return None

    # --- follow -----------------------------------------------------------------------

    def get_run(self, run_id: str) -> Run:
        self.refresh(run_id)
        return to_run(self.row(run_id))

    def list_runs(self, line_id: str) -> Sequence[Run]:
        return [to_run(row) for row in self.rows(line_id=line_id)]

    def rows(self, *, line_id: str | None = None, launch_id: str | None = None) -> list[RunRow]:
        """The newest first, each in its present state."""
        query = sa.select(RunRow).order_by(RunRow.id.desc())
        if line_id is not None:
            query = query.where(RunRow.line_id == line_id)
        if launch_id is not None:
            query = query.where(RunRow.launch_id == launch_id)
        with db.read_session() as session:
            open_runs = list(
                session.scalars(
                    query.where(RunRow.state.not_in([s.value for s in FINAL])).with_only_columns(
                        RunRow.id
                    )
                )
            )
        for run_id in open_runs:
            self.refresh(run_id)
        with db.read_session() as session:
            return list(session.scalars(query))

    def launch_row(self, launch_id: str) -> LaunchRow:
        with db.read_session() as session:
            row = session.get(LaunchRow, launch_id)
        if row is None:
            raise RunNotFoundError(
                "These runs do not exist.",
                code="training.launch_not_found",
                next_step="Go back to the list of runs.",
            )
        return row

    def launches(self, line_id: str) -> list[LaunchRow]:
        query = sa.select(LaunchRow).where(LaunchRow.line_id == line_id)
        with db.read_session() as session:
            return list(session.scalars(query.order_by(LaunchRow.id.desc())))

    def refresh(self, run_id: str) -> None:
        """Take over the state that `compute` knows. The first time a run is seen to have
        ended, its result is written down."""
        row = self.row(run_id)
        if RunState(row.state) in FINAL:
            return
        try:
            now = self._compute.get_run(run_id)
        except Exception as error:
            # Between the two steps of a start, or after a crash in between.
            if problem_of(error) is None:
                raise
            return
        state = RunState(now.state.value)
        if state in FINAL:
            self._end_from(run_id, state, now)
        elif state.value != row.state or now.reason != row.reason:
            self._change(
                run_id,
                state=state.value,
                reason=now.reason,
                next_step=now.next_step,
                started_at=now.started_at,
            )

    def events(self, run_id: str, *, after_seq: int = 0) -> Sequence[Event]:
        self.row(run_id)
        with self._lock:
            found = self._logs.pop(run_id, None) or _EventLog(self.folder(run_id).events)
            self._logs[run_id] = found
            while len(self._logs) > OPEN_LOGS:
                self._logs.popitem(last=False)
            return found.after(after_seq)

    def run_file(self, run_id: str) -> str:
        return self.row(run_id).run_file

    def record(self, run_id: str) -> RunRecord | None:
        self.row(run_id)
        return read_record(self.folder(run_id))

    def differences(self, run_id: str) -> tuple[str, tuple[Difference, ...]] | None:
        """What changed in the environment since the run that this one repeats. None when it
        repeats none, or when the worker of one of them has not started yet."""
        row = self.row(run_id)
        if row.repeats_run_id is None:
            return None
        then, now = self._environment(row.repeats_run_id), self._environment(run_id)
        if then is None or now is None:
            return None
        return row.repeats_run_id, compare_environments(then, now)

    def _environment(self, run_id: str) -> Any:
        record = read_record(self.folder(run_id))
        if record is not None:
            return record.environment
        starts = [e for e in self.events(run_id) if isinstance(e, StartEvent) and e.environment]
        return starts[-1].environment if starts else None

    def result_files(self, run_id: str) -> Sequence[ResultFile]:
        self.refresh(run_id)
        return tuple(ResultFile(**file) for file in self.row(run_id).result_files)

    def base_weights_digest(self, run_id: str) -> str | None:
        return self.row(run_id).base_weights_digest

    # --- steer ------------------------------------------------------------------------

    def pause(self, run_id: str) -> Run:
        return self._steer(run_id, "paused", self._compute.pause, {RunState.RUNNING})

    def resume(self, run_id: str) -> Run:
        return self._steer(
            run_id, "resumed", self._compute.resume, {RunState.PAUSED, RunState.FAILED}
        )

    def cancel(self, run_id: str) -> Run:
        return self._steer(
            run_id,
            "cancelled",
            self._compute.cancel,
            {RunState.QUEUED, RunState.RUNNING, RunState.PAUSED},
        )

    def _steer(
        self,
        run_id: str,
        verb: str,
        call: Callable[[str], ComputeRun],
        states: set[RunState],
    ) -> Run:
        run = self.get_run(run_id)
        if run.state not in states:
            raise RunStateError(f"This run is {run.state.value}, so it cannot be {verb}.")
        self._security.audit.record(
            f"training.run_{verb}", "run", run_id, {}, project_id=run.project_id
        )
        now = call(run_id)
        if verb == "resumed":
            # A failed run is open again.
            self._change(
                run_id,
                state=now.state.value if now.state.value not in FINAL else RunState.QUEUED.value,
                code=None,
                reason=None,
                next_step=None,
                ended_at=None,
                result_files=[],
            )
        return self.get_run(run_id)

    # --- the end ----------------------------------------------------------------------

    def _end_from(self, run_id: str, state: RunState, now: ComputeRun) -> None:
        end = next((e for e in reversed(self.events(run_id)) if isinstance(e, EndEvent)), None)
        told = end is not None and end.state is not EndState.PAUSED
        code: str
        reason: str | None
        next_step: str | None
        if end is not None and told:
            code, reason, next_step = end.code, end.message, end.next_step
        else:
            code, reason, next_step = "crashed", now.reason, now.next_step
        if state is RunState.FAILED and not told:
            reason = reason or "The training program stopped without saying why."
            next_step = next_step or "Resume the run from its last checkpoint."
        self._end(
            run_id,
            state,
            code=code if state is not RunState.CANCELLED else "cancelled",
            reason=reason,
            next_step=next_step,
            started_at=now.started_at,
            ended_at=now.ended_at,
            gpu_seconds=now.gpu_seconds,
        )

    def _end(
        self,
        run_id: str,
        state: RunState,
        *,
        code: str,
        reason: str | None,
        next_step: str | None = None,
        started_at: datetime | None = None,
        ended_at: datetime | None = None,
        gpu_seconds: int = 0,
    ) -> None:
        files = self._collect(run_id)
        results = {
            RunState.SUCCEEDED: (AuditResult.SUCCEEDED, Outcome.SUCCEEDED),
            RunState.FAILED: (AuditResult.FAILED, Outcome.FAILED),
            RunState.CANCELLED: (AuditResult.CANCELLED, Outcome.CANCELLED),
        }
        audit_result, outcome = results[state]
        with db.session() as session:
            row = session.get(RunRow, run_id)
            if row is None or RunState(row.state) in FINAL:
                return  # somebody else saw the end first
            row.state, row.code, row.reason, row.next_step = state.value, code, reason, next_step
            row.started_at = started_at or row.started_at
            row.ended_at = ended_at or utc_now()
            row.result_files = files
            self._security.audit.record(
                "training.run_ended",
                "run",
                run_id,
                {"code": code, "files": len(files)},
                category=AuditCategory.JOB,
                result=audit_result,
                project_id=row.project_id,
                session=session,
            )
        summary = {
            RunState.SUCCEEDED: f"Training of {row.model_name} is finished.",
            RunState.FAILED: f"Training of {row.model_name} failed.",
            RunState.CANCELLED: f"Training of {row.model_name} was cancelled.",
        }[state]
        self._log_line(
            row.line_id,
            run_id,
            outcome,
            summary,
            reason if state is not RunState.SUCCEEDED else None,
        )
        self._settle(row, gpu_seconds)

    def _settle(self, row: RunRow, gpu_seconds: int) -> None:
        """Records the GPU time, and frees the money that was held."""
        if gpu_seconds <= 0:
            if row.reservation_id is not None:
                self._cost.release(row.reservation_id)
            return
        spec = load_run_file(row.run_file)
        entry = CostEntry(
            key=f"training:{row.id}",
            occurred_at=row.started_at or row.created_at,
            scope=scope_of(row.project_id, row.line_id, row.id),
            source=CostSource(SourceKind.JOB, row.id),
            item=spec.base_model.id,
            path=THIS_COMPUTER if spec.target.kind is not TargetKind.SSH else row.target_id,
            usage=GpuUsage(1, gpu_seconds),
        )
        if row.reservation_id is not None:
            self._cost.settle(row.reservation_id, entry)
        else:
            self._cost.record(entry)

    def _collect(self, run_id: str) -> list[dict[str, Any]]:
        """The files that make a model version: the adapter of the last stage that ended, or
        else the best checkpoint of a run that did not get that far."""
        folder = self.folder(run_id)
        place = _result_folder(folder)
        if place is None:
            return []
        files = [place / name for name in RESULT_NAMES if (place / name).is_file()]
        if not any(file.suffix == ".safetensors" for file in files):
            return []
        return [
            {"name": path.name, "digest": file_digest(path), "size_bytes": path.stat().st_size}
            for path in [*files, folder.run_file]
        ]

    def result_folder(self, run_id: str) -> Path | None:
        """Where the files of `result_files` are."""
        return _result_folder(self.folder(run_id))

    # --- small helpers ----------------------------------------------------------------

    def row(self, run_id: str) -> RunRow:
        with db.read_session() as session:
            row = session.get(RunRow, run_id)
        if row is None:
            raise RunNotFoundError("This run does not exist.")
        return row

    def _change(self, run_id: str, **values: object) -> None:
        with db.session() as session:
            session.execute(sa.update(RunRow).where(RunRow.id == run_id).values(**values))

    def _log_line(
        self, line_id: str, run_id: str, outcome: Outcome, summary: str, reason: str | None
    ) -> None:
        self._projects.log(
            line_id,
            LineEvent(
                stage=LineStage.TRAIN,
                summary=summary,
                trigger=Trigger(kind=TriggerKind.USER, name="Local user"),
                outcome=outcome,
                run_id=run_id,
                result_path=f"/training/runs/{run_id}",
                reason=reason,
            ),
        )


class _EventLog:
    """The events of one run, read once and then only what is new."""

    def __init__(self, path: Path) -> None:
        self._reader = EventReader(path)
        self._events: list[Event] = []

    def after(self, seq: int) -> list[Event]:
        self._events += self._reader.read()
        if not self._events or self._events[-1].seq <= seq:
            return []
        return [event for event in self._events if event.seq > seq]


def _result_folder(folder: RunFolder) -> Path | None:
    done = sorted(folder.adapter.glob("stage-*/nx_adapter.json"))
    if done:
        return done[-1].parent
    best = None
    for event in EventReader(folder.events).read():
        if event.type == "checkpoint" and (event.best or best is None):
            path = folder.resolve(event.path)
            best = path if path.is_dir() else best
    return best


def to_run(row: RunRow) -> Run:
    return Run(
        id=row.id,
        project_id=row.project_id,
        line_id=row.line_id,
        spec=load_run_file(row.run_file),
        state=RunState(row.state),
        reason=row.reason if row.state != RunState.SUCCEEDED else None,
        next_step=row.next_step,
        parent_run_id=row.parent_run_id,
        repeats_run_id=row.repeats_run_id,
        launch_id=row.launch_id,
        created_at=row.created_at,
        ended_at=row.ended_at,
        sample=row.sample,
    )


def changes_of(row: RunRow) -> Mapping[str, Any]:
    return dict(row.changes)
