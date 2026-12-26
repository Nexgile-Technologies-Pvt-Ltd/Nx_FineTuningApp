"""What `training` does: it starts runs, follows them, and keeps what came out.

The parts it needs answer for themselves: `catalogue` says whether a model may be used,
`datasets` whether a version may be trained on, `compute` starts the worker, and `cost` holds
the money. This module prepares the run folder and reads what the worker wrote.
"""

from __future__ import annotations

import contextlib
import logging
import shutil
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from pydantic import BaseModel

from nx_engine import __version__
from nx_engine.contracts.catalogue import (
    Catalogue,
    LocalModel,
    ModelEntry,
    ModelNotOnThisComputerError,
    Purpose,
)
from nx_engine.contracts.compute import (
    LOCAL_TARGET_ID,
    Compute,
    ComputeRun,
    DoesNotFitError,
    Estimate,
    Gpu,
    Override,
)
from nx_engine.contracts.compute import RunState as ComputeRunState
from nx_engine.contracts.cost import BudgetDecision, BudgetRefusedError, Cost
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.distill import may_score
from nx_engine.contracts.evaluation import Evaluation
from nx_engine.contracts.fit import Fit, RunKind
from nx_engine.contracts.pricing import Money, Pricing
from nx_engine.contracts.projects import LineEvent, Outcome, Projects, Trigger, TriggerKind
from nx_engine.contracts.projects import Stage as LineStage
from nx_engine.contracts.registry import TOPIC_FILES_DELETED, Gates, Registry
from nx_engine.contracts.security import (
    LOCAL_USER,
    THE_APP,
    AuditCategory,
    AuditResult,
    Security,
    WorkspaceFiles,
)
from nx_engine.contracts.training import (
    CHECKPOINT_FILE,
    RUN_FINISHED,
    WHOLE_MODEL_FILES,
    BaseModelRef,
    Difference,
    EndEvent,
    EndState,
    Event,
    EventReader,
    Method,
    Parent,
    ResultFile,
    RewardSample,
    Run,
    RunFolder,
    RunNotFoundError,
    RunRecord,
    RunSpec,
    RunState,
    RunStateError,
    StartEvent,
    StartFrom,
    Training,
    TrainingError,
    compare_environments,
    dump_run_file,
    load_run_file,
    read_record,
)
from nx_engine.core import artifacts, db, events, host, licence, registry
from nx_engine.core.errors import StorageError
from nx_engine.core.events import Event as EngineEvent
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now

from . import money
from .choices import LaunchChoices
from .downloads import (
    LOADING,
    LOADING_REASON,
    LOADING_TEACHER_REASON,
    Download,
    Downloads,
    ModelLoading,
)
from .forks import (
    KeptCheckpoint,
    changed_fields,
    checkpoint_folder,
    copy_checkpoint,
    kept_checkpoints,
    require_fit,
    require_steps_left,
    with_changes,
)
from .graders import GraderTests
from .keeper import CheckpointKeeper
from .line import RUN_FILES, TrainingOfALine
from .locks import (
    TEACHER,
    checkpoint_state,
    find_all,
    find_file,
    lock_run,
    parts_of,
    read_file,
    unlock_run,
)
from .models import LaunchRow, RunRow, SearchRow, TrialRow
from .plan import (
    Planner,
    best_gpu,
    check_target,
    problem_of,
    run_estimate,
    scope_of,
    upper_amount,
)
from .prepare import check_dataset, prepare_run_folder
from .rewards import RewardDesk
from .rules import require_confirmed, unusual
from .scripts import Scripts
from .searches import Searches
from .starts import StartAdapter, bring, check_start, check_teacher, find, finished_adapters
from .tools import ToolSets

log = logging.getLogger(__name__)

RESUMABLE = frozenset({RunState.PAUSED, RunState.FAILED})
FINAL = frozenset({RunState.SUCCEEDED, RunState.FAILED, RunState.CANCELLED})
RESULT_NAMES = (
    "adapter_model.safetensors",
    "adapters.safetensors",
    "adapter_config.json",
    *WHOLE_MODEL_FILES,
)
OUT_OF_MONEY = "budget"
"""The code of a run that was paused because its budget has no more room."""
LOOK_EVERY_S = 10.0
OPEN_LOGS = 8
SAMPLES_AT_ONCE = 200
"""Answers that the run screen shows at most (proposed)."""
GPUS_KEPT_S = 60.0
"""How long the GPU of a target is known without asking `compute` again."""
"""Event files that are kept read in memory, for the screens that follow a run."""


def create() -> Training:
    """Return the implementation of this module's contract. The registry calls this once."""
    return TrainingService(folder=host.runs_dir)


def start() -> None:
    """The engine calls this when the workspace is open."""
    training = service()
    registry.get(Projects).register(
        TrainingOfALine(
            lambda line_id: training.rows(line_id=line_id, with_trials=True), training.folder
        )
    )
    registry.get(Security).retention.register(
        CheckpointKeeper(
            training.folder, lambda: registry.get(Security), lambda: registry.get(Datasets)
        )
    )
    _stop_listening[:] = [events.subscribe(TOPIC_FILES_DELETED, training.on_version_files_deleted)]
    training.watch()
    training.searches.watch()
    training.rewards.watch()


def stop() -> None:
    """The engine calls this before the workspace closes. The workers go on."""
    while _stop_listening:
        _stop_listening.pop()()
    service().rewards.stop_watching()
    service().searches.stop_watching()
    service().stop_watching()


_stop_listening: list[Callable[[], None]] = []


def _models_of(spec: RunSpec) -> list[tuple[BaseModelRef, Purpose]]:
    """The base model, and then each teacher of on-policy distillation."""
    teachers = [(teacher, Purpose.TEACHER) for teacher in spec.teachers]
    return [(spec.base_model, Purpose.BASE), *teachers]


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
        self._closing = threading.Event()
        self._watcher: threading.Thread | None = None
        self._held_here: set[str] = set()
        """Runs whose money was held since this engine started."""
        self._started_here: set[str] = set()
        """Runs that this engine starts or has started."""
        self._downloads = Downloads()
        self._gpus: dict[str, tuple[float, Gpu | None]] = {}
        self.searches = Searches(self)
        self.scripts = Scripts(folder)
        self.graders = GraderTests(
            lambda: registry.get(Evaluation),
            lambda: self._datasets,
            lambda: self._security,
            lambda: self._catalogue,
            lambda: registry.get(Gates),
        )
        self.rewards = RewardDesk(self.folder, lambda: registry.get(Evaluation))
        self.tools = ToolSets(lambda: self._datasets, lambda: self._security)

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

    def files_of_project(self, project_id: str) -> WorkspaceFiles:
        """What locks and reads the files of the runs of this project (DSK-12, NFR-4)."""
        return self._security.files.for_project(project_id)

    @property
    def planner(self) -> Planner:
        return Planner(
            catalogue=self._catalogue,
            compute=self._compute,
            cost=self._cost,
            datasets=self._datasets,
            fit=registry.get(Fit),
            find_start=self.start_adapter,
            graders_passed=self.graders_passed,
        )

    def start_adapter(self, start_from: StartFrom) -> StartAdapter:
        """The adapter of an earlier run, by its digest."""
        row = self.row(start_from.run_id)
        return find(
            start_from,
            name=row.name,
            project_id=row.project_id,
            line_id=row.line_id,
            spec=load_run_file(row.run_file),
            folder=self.folder(row.id),
            files=self.files_of_project(row.project_id),
        )

    def newest_adapter(self, run_id: str) -> StartAdapter:
        """Of the last part of this run that ended. Another run can go on from it."""
        row = self.row(run_id)
        found = finished_adapters(
            self.folder(run_id), self.files_of_project(row.project_id), models=False
        )
        if not found:
            raise TrainingError(
                f"No part of “{row.name}” has ended with an adapter, so there is nothing to start "
                "from.",
                code="training.adapter_not_found",
                status=404,
                next_step="Choose a run that is finished, or fork this one from a checkpoint.",
            )
        return self.start_adapter(StartFrom(run_id=run_id, adapter_digest=found[0][0].digest))

    def folder(self, run_id: str) -> RunFolder:
        return RunFolder(self._folder() / run_id)

    def has_adapter(self, row: RunRow) -> bool:
        """Another run can go on from it."""
        files = self.files_of_project(row.project_id)
        return bool(finished_adapters(self.folder(row.id), files, models=False))

    # --- start ------------------------------------------------------------------------

    def launch(
        self,
        run_spec: RunSpec,
        *,
        project_id: str,
        line_id: str,
        override_reason: str | None = None,
    ) -> Run:
        """Start one run from a run file. `override_reason` starts it although the estimate says
        that it may not fit."""
        self.check_line(project_id, line_id)
        override = (
            Override(reason=override_reason, actor=LOCAL_USER.name) if override_reason else None
        )
        run_id = self._add_run(run_spec, project_id=project_id, line_id=line_id, override=override)
        problem = self._start(run_id)
        if problem is not None:
            raise problem
        return self.get_run(run_id)

    def check(self, run_spec: RunSpec, *, project_id: str, line_id: str) -> list[TrainingError]:
        """Everything that `launch` would refuse now, besides the dataset (#14, dev12). Nothing
        is started, held or noted: the licence is asked with `only_look`, and nobody is asked for
        the decision about a teacher. `launch` does that, with GateOpenError."""
        problems: list[TrainingError] = []

        def ask(step: Callable[[], object]) -> bool:
            try:
                step()
            except Exception as error:
                problem = problem_of(error)
                if problem is None:
                    raise
                status = getattr(error, "status", None)
                problems.append(
                    TrainingError(
                        problem.detail,
                        code=problem.code,
                        next_step=problem.next_step,
                        status=status if isinstance(status, int) else None,
                    )
                )
                return False
            return True

        target_id = run_spec.target.id or LOCAL_TARGET_ID
        ask(lambda: self.check_line(project_id, line_id))
        ask(licence.need)
        if run_spec.script is not None:
            ask(lambda: self.scripts.require_runnable(run_spec, project_id))
        ask(lambda: self.graders_passed(run_spec, project_id, line_id))
        for model, purpose in _models_of(run_spec):
            ask(partial(self._may_use, model, purpose, project_id, line_id))
        entry: list[ModelEntry] = []
        if not ask(lambda: entry.append(self._catalogue.get_model(run_spec.base_model.id))):
            return problems
        ask(lambda: check_target(run_spec, entry[0], self._folder_if_here(run_spec.base_model.id)))
        if run_spec.start_from is not None:
            start_from = run_spec.start_from
            ask(
                lambda: check_start(
                    run_spec, self.start_adapter(start_from), entry[0].name, project_id
                )
            )
        ask(lambda: self._teacher_adapters(run_spec, project_id))
        ask(lambda: self._fits(run_spec, target_id))
        ask(lambda: self._budget_allows(run_spec, target_id, project_id, line_id))
        return problems

    def graders_passed(self, spec: RunSpec, project_id: str, line_id: str) -> None:
        """Reinforcement tuning starts only after its graders passed their own test (TRN-13), and
        an agent only with tools of its own line, as they were kept (TRN-14)."""
        for number, stage in enumerate(spec.stages):
            if stage.tools is not None:
                self.tools.require(stage.tools, project_id=project_id, line_id=line_id)
            if stage.method is Method.GRPO and stage.grader is None:
                raise TrainingError(
                    f"Part {number + 1} learns from graders, and none are chosen.",
                    code="training.no_graders",
                    next_step="Test the graders of a test set, then choose the test that they "
                    "passed.",
                )
            if stage.grader is not None:
                self.graders.require_passed(
                    stage.grader,
                    project_id=project_id,
                    line_id=line_id,
                    dataset_version_id=stage.dataset.version_id,
                )

    def _may_use(
        self, model: BaseModelRef, purpose: Purpose, project_id: str, line_id: str
    ) -> None:
        decision = self._catalogue.licence_check(
            model.id,
            purpose,
            project_id=project_id,
            line_id=line_id,
            only_look=True,
        )
        if not decision.allowed:
            raise TrainingError(
                decision.reason,
                code=f"catalogue.{decision.code.value}",
                next_step=decision.next_step,
            )

    def _folder_if_here(self, model_id: str) -> Path | None:
        """The files of a model, when they are on this computer. Some checks need them."""
        try:
            return self._catalogue.local_files(model_id, to_train=True).folder
        except ModelNotOnThisComputerError:
            return None

    def _fits(self, spec: RunSpec, target_id: str) -> None:
        estimate = self._estimate(spec, target_id)
        if estimate.is_blocked:
            raise DoesNotFitError(estimate.headline, estimate=estimate)

    def _budget_allows(self, spec: RunSpec, target_id: str, project_id: str, line_id: str) -> None:
        estimate = self._estimate(spec, target_id)
        amount = upper_amount(
            estimate.cost.high_micros, estimate.cost.currency, self.planner.target(target_id)
        )
        decision = self._cost.check_budget(
            scope_of(project_id, line_id), amount, model=spec.base_model.id
        )
        if not decision.allowed:
            raise BudgetRefusedError(decision)

    def launch_file(
        self,
        run_file: str,
        *,
        project_id: str,
        line_id: str,
        confirmed_unusual: Sequence[str] = (),
    ) -> Run:
        """Start one run from the text of a run file. When an earlier run used the same file,
        the new one points to it, so that differences between the two can be listed."""
        spec = load_run_file(run_file)
        require_confirmed(unusual(spec), confirmed_unusual)
        return self.launch(spec, project_id=project_id, line_id=line_id)

    def launch_candidates(
        self,
        choices: LaunchChoices,
        confirmed: Sequence[str],
        *,
        actor: str,
        confirmed_unusual: Sequence[str] = (),
    ) -> tuple[str, list[Run]]:
        """Start the candidates whose run files were confirmed. `confirmed` holds the digests
        that the plan showed. One that cannot start does not stop the others."""
        self.check_line(choices.project_id, choices.line_id)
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
        require_confirmed([one for _, plan in chosen for one in plan.unusual], confirmed_unusual)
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
            override = (
                Override(reason=candidate.override_reason, actor=actor)
                if candidate.override_reason
                else None
            )
            run_ids.append(
                self._add_run(
                    load_run_file(planned.run_file or ""),
                    project_id=choices.project_id,
                    line_id=choices.line_id,
                    launch_id=launch_id,
                    target_id=choices.target_id,
                    override=override,
                )
            )
            # A problem is kept with the run, and the next candidate still starts.
            self._start(run_ids[-1])
        return launch_id, [self.get_run(run_id) for run_id in run_ids]

    def start_trial(
        self,
        spec: RunSpec,
        search: SearchRow,
        trial: Callable[[str], TrialRow],
        *,
        max_seconds: int,
    ) -> None:
        """Start one run of a search. A problem is kept with the run."""
        self._start(
            self._add_run(
                spec,
                project_id=search.project_id,
                line_id=search.line_id,
                target_id=search.target_id,
                trial=trial,
                max_seconds=max_seconds,
            )
        )

    def repeat(self, run_id: str) -> Run:
        """Start a run again from its own file."""
        row = self.row(run_id)
        spec = load_run_file(row.run_file)
        self.check_line(row.project_id, row.line_id)
        new = self._add_run(
            spec, project_id=row.project_id, line_id=row.line_id, repeats_run_id=run_id
        )
        problem = self._start(new)
        if problem is not None:
            raise problem
        return self.get_run(new)

    def checkpoints(self, run_id: str) -> list[KeptCheckpoint]:
        """Those that a fork can begin with, the newest first."""
        return kept_checkpoints(self.folder(run_id), self.events(run_id))

    def fork(
        self,
        run_id: str,
        *,
        stage: int,
        step: int,
        changes: Mapping[str, Any],
        override: Override | None = None,
        confirmed_unusual: Sequence[str] = (),
    ) -> Run:
        """Start a new run that goes on from a checkpoint of this one. `changes` maps fields of
        the run file, such as `stages[0].settings.epochs`, to their new values."""
        row = self.row(run_id)
        old = load_run_file(row.run_file)
        if old.script is not None:
            raise TrainingError(
                "A run of a custom script cannot be forked, because its checkpoints belong to "
                "the script.",
                code="training.script_run_cannot_fork",
                next_step="Resume the run, or start a new one with changed settings.",
            )
        if stage >= len(old.stages):
            raise TrainingError(f"This run has no stage {stage + 1}.")
        source = checkpoint_folder(self.folder(run_id), stage, step)
        if find_file(source / CHECKPOINT_FILE) is None:
            raise TrainingError(
                f"The checkpoint of step {step} is not on this computer any more. A run keeps "
                "only its newest checkpoints and the best one.",
                code="training.checkpoint_not_found",
                status=404,
                next_step="Choose one of the checkpoints that are still there.",
            )
        spec = with_changes(old, {"name": f"{row.name[:160]}, from step {step}"} | dict(changes))
        changed = changed_fields(old, spec)
        changed.pop("name", None)
        require_fit(changed, stage)
        require_steps_left(spec, stage, step, self.events(run_id))
        require_confirmed(unusual(spec, only=list(changed)), confirmed_unusual)
        if checkpoint_state(self.files_of_project(row.project_id), source) is None:
            raise TrainingError(
                f"The checkpoint of step {step} is damaged, so no run can go on from it.",
                code="training.checkpoint_damaged",
                status=409,
                next_step="Choose another checkpoint.",
            )
        self.check_line(row.project_id, row.line_id)
        if override is None:
            estimate = self._estimate(spec, row.target_id)
            if estimate.is_blocked:
                raise DoesNotFitError(estimate.headline, estimate=estimate)
        begin = _Begin(
            run_id=run_id,
            stage=stage,
            parent=Parent(run_id=run_id, checkpoint_step=step, changes=changed),
        )
        new = self._add_run(
            spec,
            project_id=row.project_id,
            line_id=row.line_id,
            target_id=row.target_id,
            override=override,
            begin=begin,
        )
        problem = self._start(new)
        if problem is not None:
            raise problem
        return self.get_run(new)

    def check_line(self, project_id: str, line_id: str) -> None:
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
        override: Override | None = None,
        begin: _Begin | None = None,
        trial: Callable[[str], TrialRow] | None = None,
        max_seconds: int | None = None,
    ) -> str:
        # A team server whose licence has ended starts no new training (NFR-2). Runs that are
        # under way, and paused ones, go on.
        licence.need()
        self._teachers_may_score(spec, project_id, line_id)
        run_id = new_id()
        of_search = trial(run_id) if trial else None
        self._started_here.add(run_id)
        try:
            model_name = self._catalogue.get_model(spec.base_model.id).name
        except Exception as error:
            if problem_of(error) is None:
                raise
            model_name = spec.base_model.id
        strange = [one.field for one in unusual(spec)]
        allowed = registry.get(Fit).may_start(line_id, RunKind.TUNE)
        with db.session() as session:
            if repeats_run_id is None and begin is None and of_search is None:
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
                    search_id=of_search.search_id if of_search else None,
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
                    parent_run_id=begin.run_id if begin else None,
                    parent_step=begin.parent.checkpoint_step if begin else None,
                    changes={name: list(pair) for name, pair in begin.parent.changes.items()}
                    if begin
                    else {},
                    start_with=_StartWith(
                        override=override, begin=begin, max_seconds=max_seconds
                    ).model_dump(mode="json"),
                    estimate_id=allowed.estimate_id,
                    verdict_id=allowed.verdict_id,
                    created_at=utc_now(),
                )
            )
            if of_search is not None:
                session.flush()  # The run has to be there first.
                session.add(of_search)
            self._security.audit.record(
                "training.run_started",
                "run",
                run_id,
                {
                    "model": spec.base_model.id,
                    "run_file_digest": spec.digest,
                    "dataset_version": spec.stages[0].dataset.version_id,
                }
                | ({"parent_run_id": begin.run_id} if begin else {})
                | ({"start_from_run_id": spec.start_from.run_id} if spec.start_from else {})
                | ({"unusual_values": ", ".join(strange)} if strange else {})
                | ({"override_reason": override.reason} if override else {})
                | ({"search_id": of_search.search_id} if of_search else {}),
                category=AuditCategory.JOB,
                result=AuditResult.STARTED,
                project_id=project_id,
                session=session,
            )
        if of_search is not None:
            return run_id  # The run log has one line for the whole search.
        summary = f"Training of {model_name} started"
        if begin:
            summary += f" from step {begin.parent.checkpoint_step} of an earlier run"
        elif spec.start_from:
            summary += " from the adapter of an earlier run"
        self._log_line(line_id, run_id, Outcome.STARTED, f"{summary}.", None)
        return run_id

    def _start(self, run_id: str) -> Exception | None:
        """Checks everything once more, prepares the folder and hands the run to `compute`. A run
        whose model is not here waits for the download, in a thread.
        A problem ends the run with its reason, and is returned."""
        row = self.row(run_id)
        spec = load_run_file(row.run_file)
        try:
            self._check_models(row, spec)
            if spec.script is not None:
                self.scripts.require_runnable(spec, row.project_id)
            self.graders_passed(spec, row.project_id, row.line_id)
            entry = self._catalogue.get_model(spec.base_model.id)
            check_target(spec, entry, None)
            if spec.start_from:
                start = self.start_adapter(spec.start_from)
                check_start(spec, start, entry.name, row.project_id)
            self._teacher_adapters(spec, row.project_id)
            # Before a download, so that nobody waits for hours to hear that the budget is empty.
            self._hold_first(row, spec)
            try:
                models = self._files_of(row, spec)
            except ModelNotOnThisComputerError:
                reason = LOADING_TEACHER_REASON if spec.teachers else LOADING_REASON
                self._change(run_id, code=LOADING, reason=reason)
                self._downloads.begin(run_id, lambda download: self._load(row, spec, download))
            else:
                self._hand_over(row, spec, models)
        except Exception as error:
            self._could_not_start(run_id, error)
            return error
        return None

    def _load(self, row: RunRow, spec: RunSpec, download: Download) -> None:
        """Brings the base model and its teachers, and starts the run. Works in a thread of its
        own."""
        try:
            try:
                for model_id in dict.fromkeys(model.id for model, _ in _models_of(spec)):
                    if self._folder_if_here(model_id) is not None:
                        continue
                    download.next_model()
                    self._catalogue.fetch(
                        model_id,
                        project_id=row.project_id,
                        line_id=row.line_id,
                        job_id=row.id,
                        to_train=True,
                        on_progress=download.report,
                        is_cancelled=download.stop.is_set,
                    )
            except Exception:
                if not download.stop.is_set():
                    raise
            if download.stop.is_set():
                if not self._closing.is_set():
                    self._end(row.id, RunState.CANCELLED, code="cancelled", reason=None)
                return  # Without an end, the next engine goes on with it.
            # Hours have gone by, so everything is asked again.
            self.check_line(row.project_id, row.line_id)
            self._check_models(row, spec)
            self._hand_over(row, spec, self._files_of(row, spec))
        except Exception as error:
            self._could_not_start(row.id, error)

    def _hand_over(self, row: RunRow, spec: RunSpec, models: Sequence[LocalModel]) -> None:
        """Prepares the folder, and gives the run to `compute`. `models` has the base model and
        then each teacher."""
        model, *teachers = models
        check_target(spec, self._catalogue.get_model(spec.base_model.id), model.folder)
        how = _StartWith.model_validate(row.start_with or {})
        begin, folder = how.begin, self.folder(row.id)
        start = (
            copy_checkpoint(
                self.folder(begin.run_id),
                folder,
                begin.stage,
                begin.parent.checkpoint_step,
                self.files_of_project(self.row(begin.run_id).project_id),
            )
            if begin
            else None
        )
        if spec.script is not None:
            self.scripts.bring(spec, folder)
        inputs = prepare_run_folder(
            folder,
            spec,
            self._datasets,
            code_version=__version__,
            parent=begin.parent if begin else None,
            start_adapter=(self._bring(spec.start_from, folder) if spec.start_from else None),
            teacher_adapters={
                number: bring(
                    adapter,
                    folder,
                    self.files_of_project(row.project_id),
                    f"{TEACHER}/stage-{number}",
                )
                for number, adapter in self._teacher_adapters(spec, row.project_id).items()
            },
            start_checkpoint=start,
            base_weights_digest=model.weights_digest,
            max_seconds=how.max_seconds,
            tools=lambda ref: self.tools.require(
                ref, project_id=row.project_id, line_id=row.line_id
            ),
        )
        for stage in spec.stages:
            self._datasets.record_use(
                stage.dataset.version_id, user_kind="run", user_id=row.id, user_name=row.name
            )
        self._change(
            row.id,
            sample=inputs.sample,
            base_weights_digest=inputs.base_weights_digest,
            code=None,
            reason=None,
        )
        licence.need()  # A run can wait for its download past the last day of the licence.
        self._compute.submit(
            spec.model_dump(mode="json", by_alias=True),
            row.target_id,
            run_id=row.id,
            run_dir=folder.path,
            model_dir=model.folder,
            teacher_dirs=[teacher.folder for teacher in teachers],
            override=how.override,
        )
        self._change(row.id, start_with=None)

    def _bring(self, start_from: StartFrom, folder: RunFolder) -> str:
        start = self.start_adapter(start_from)
        return bring(start, folder, self.files_of_project(start.project_id))

    def _teacher_adapters(self, spec: RunSpec, project_id: str) -> dict[int, StartAdapter]:
        """For each stage whose teacher is a model of this project with an adapter."""
        found = {}
        for number, stage in enumerate(spec.stages):
            if stage.teacher is not None and stage.teacher.adapter is not None:
                found[number] = self.start_adapter(stage.teacher.adapter)
                check_teacher(stage.teacher, found[number], project_id)
        return found

    def _could_not_start(self, run_id: str, error: Exception) -> None:
        problem = problem_of(error)
        if problem is None:
            log.error("run %s could not be started", run_id, exc_info=error)
        self._end(
            run_id,
            RunState.FAILED,
            code=problem.code if problem else "training.not_started",
            reason=problem.detail if problem else "The run could not be prepared.",
            next_step=problem.next_step if problem else "Try again. The app log has details.",
        )

    def _start_again(self, row: RunRow) -> None:
        """The engine ended between the click and the start of the worker, for example during a
        download. That run goes on from there."""
        self._started_here.add(row.id)
        try:
            self._compute.get_run(row.id)
        except Exception as error:
            if problem_of(error) is None:
                raise
            self._start(row.id)
        else:
            self._change(row.id, start_with=None, code=None, reason=None)

    def server_state(self, row: RunRow) -> ServerState:
        """What `compute` does for a run on a server or in the cluster, whether the line to it is
        up, and when a run that waits in the cluster may begin."""
        if RunState(row.state) in FINAL:
            return ServerState()
        try:
            now = self._compute.get_run(row.id)
        except Exception as error:
            if problem_of(error) is None:
                raise
            return ServerState()  # Not handed to `compute` yet.
        return ServerState(
            step=now.step,
            connected=now.connected,
            expected_start=now.expected_start if now.state is ComputeRunState.QUEUED else None,
            interruptions=now.interruptions,
        )

    def loading(self, run_id: str) -> ModelLoading | None:
        """How far the download of its base model is. None when it waits for none."""
        return self._downloads.view(run_id)

    def _teachers_may_score(self, spec: RunSpec, project_id: str, line_id: str) -> None:
        """Raises GateOpenError until a person has decided, in a project that wants it (REG-4)."""
        for teacher in spec.teachers:  # Nobody is asked about one that its terms rule out.
            self._may_use(teacher, Purpose.TEACHER, project_id, line_id)
        question = may_score(
            spec,
            project_id=project_id,
            line_id=line_id,
            catalogue=self._catalogue,
            versions=registry.get(Registry),
        )
        if question is not None:
            registry.get(Gates).require(question)

    def _check_models(self, row: RunRow, spec: RunSpec) -> None:
        """Before each start, also after a pause or a download: a licence and a decision can end."""
        for model, purpose in _models_of(spec):
            decision = self._catalogue.licence_check(
                model.id,
                purpose,
                project_id=row.project_id,
                line_id=row.line_id,
                job_id=row.id,
            )
            if not decision.allowed:
                raise TrainingError(
                    decision.reason,
                    code=f"catalogue.{decision.code.value}",
                    next_step=decision.next_step,
                )
        self._teachers_may_score(spec, row.project_id, row.line_id)

    def _files_of(self, row: RunRow, spec: RunSpec) -> list[LocalModel]:
        """The files of the base model and then of each teacher on this computer, when they are
        those that the run file names."""
        found = []
        for wanted, purpose in _models_of(spec):
            model = self._catalogue.local_files(wanted.id, to_train=True)
            if model.revision != wanted.commit:
                name = row.model_name if purpose is Purpose.BASE else wanted.id
                raise TrainingError(
                    f"The files of {name} on this computer are not of the commit that "
                    "the run file names.",
                    code="training.model_commit_conflict",
                    status=409,
                    next_step="Download this commit of the model, or start a new run with the "
                    "files that are here.",
                )
            found.append(model)
        return found

    # --- money ------------------------------------------------------------------------

    def _hold_first(self, row: RunRow, spec: RunSpec) -> None:
        estimate = self._estimate(spec, row.target_id)
        amount = upper_amount(
            estimate.cost.high_micros, estimate.cost.currency, self.planner.target(row.target_id)
        )
        self._change(
            row.id,
            planned_seconds=estimate.time.high_seconds,
            planned_micros=amount.micros if amount else None,
            currency=amount.currency if amount else None,
            # As it was at the start, also when the run is started again after a restart.
            estimate=row.estimate or run_estimate(estimate).model_dump(mode="json"),
        )
        self._hold(self.row(row.id), running=False)

    def _estimate(self, spec: RunSpec, target_id: str) -> Estimate:
        return self.planner.estimate(spec, target_id)

    def _hold(self, row: RunRow, *, running: bool) -> None:
        if values := money.hold(self._cost, row, running=running):
            self._change(row.id, **values)
        self._held_here.add(row.id)

    def _settle(self, run_id: str, gpu_seconds: int) -> None:
        row = self.row(run_id)
        spec = load_run_file(row.run_file)
        gpu = self._gpu_of(row.target_id)
        self._change(run_id, **money.settle(self._cost, row, spec, gpu_seconds, gpu))
        self._held_here.discard(run_id)

    def _gpu_of(self, target_id: str) -> Gpu | None:
        """The GPU that a run on this target uses. None when nobody can say it now."""
        known = self._gpus.get(target_id)
        if known is not None and time.monotonic() - known[0] < GPUS_KEPT_S:
            return known[1]
        try:
            targets = self._compute.targets()
        except Exception as error:
            if problem_of(error) is None:
                raise
            return None
        gpu = next((best_gpu(one.gpus) for one in targets if one.id == target_id), None)
        self._gpus[target_id] = (time.monotonic(), gpu)
        return gpu

    def version_of(self, row: RunRow) -> str | None:
        """The model version that the registry made from this run. None before it ends, and when
        there is no registry."""
        if RunState(row.state) not in FINAL or not row.result_files:
            return None
        try:
            version = registry.get(Registry).find_by_run(row.id)
        except Exception as error:
            if problem_of(error) is None:
                raise
            return None
        return version.id if version else None

    def price_per_hour(self, row: RunRow) -> Money | None:
        """What the ledger pays for an hour of this run, from the same price as its entries."""
        try:
            pricing = registry.get(Pricing)
        except Exception as error:
            if problem_of(error) is None:
                raise
            return None
        spec = load_run_file(row.run_file)
        return money.price_per_hour(pricing, row, spec, self._gpu_of(row.target_id))

    def _keep_in_budget(self, row: RunRow) -> None:
        """Holds the next part of a run that takes longer than planned, or pauses the run."""
        try:
            if row.id not in self._held_here:
                self._hold(row, running=True)
                row = self.row(row.id)
            seen = self.events(row.id)
            used = seen[-1].elapsed_s if seen else 0.0
            if values := money.hold_more(self._cost, row, used):
                self._change(row.id, **values)
        except BudgetRefusedError as error:
            self._pause_for_budget(row, error.decision)

    def _pause_for_budget(self, row: RunRow, decision: BudgetDecision) -> None:
        self._security.audit.record(
            "training.run_paused",
            "run",
            row.id,
            {"code": decision.code},
            category=AuditCategory.JOB,
            project_id=row.project_id,
        )
        self._change(
            row.id,
            code=OUT_OF_MONEY,
            reason=f"The run is saved and paused, because its budget has no more room. "
            f"{decision.reason}",
            next_step=f"{decision.next_step} Then resume the run.",
        )
        self._compute.pause(row.id)

    # --- look after runs --------------------------------------------------------------

    def watch(self) -> None:
        """Look at the open runs now and then, also when no screen asks for them."""
        self._closing.clear()
        self._watcher = threading.Thread(target=self._watch, name="training", daemon=True)
        self._watcher.start()

    def stop_watching(self) -> None:
        self._closing.set()
        if self._watcher is not None:
            self._watcher.join()
        self._downloads.stop_all()

    def _watch(self) -> None:
        self.lock_ended_runs()
        while not self._closing.wait(LOOK_EVERY_S):
            try:
                self.look_after_runs()
            except Exception:
                log.exception("the open runs could not be looked at")

    def lock_ended_runs(self) -> None:
        """In case the power went off between the end of a run and its lock."""
        ended = [state.value for state in FINAL]
        query = sa.select(RunRow.id, RunRow.project_id).where(RunRow.state.in_(ended))
        with db.read_session() as session:
            runs = list(session.execute(query))
        for run_id, project_id in runs:
            self._lock_files(run_id, project_id)

    def _lock_files(self, run_id: str, project_id: str) -> None:
        try:
            lock_run(self.files_of_project(project_id), self.folder(run_id))
        except Exception:
            # It stays readable until the next start of the engine, which tries again.
            log.exception("the files of the run %s could not be locked", run_id)

    def look_after_runs(self) -> None:
        """Writes down what ended, and keeps each running one in its budget."""
        states = [RunState.QUEUED.value, RunState.RUNNING.value]
        with db.read_session() as session:
            ids = list(session.scalars(sa.select(RunRow.id).where(RunRow.state.in_(states))))
        for run_id in ids:
            try:
                row = self.row(run_id)
                if row.start_with is not None and run_id not in self._started_here:
                    self._start_again(row)
                self.refresh(run_id)
                row = self.row(run_id)
                if row.state == RunState.RUNNING and row.code != OUT_OF_MONEY:
                    self._keep_in_budget(row)
            except Exception:
                log.exception("the run %s could not be looked at", run_id)

    # --- follow -----------------------------------------------------------------------

    def get_run(self, run_id: str) -> Run:
        self.refresh(run_id)
        return to_run(self.row(run_id))

    def list_runs(self, line_id: str) -> Sequence[Run]:
        return [to_run(row) for row in self.rows(line_id=line_id)]

    def rows(
        self,
        *,
        line_id: str | None = None,
        launch_id: str | None = None,
        with_trials: bool = False,
    ) -> list[RunRow]:
        """The newest first, each in its present state. The trials of a search have a list of
        their own."""
        query = sa.select(RunRow).order_by(RunRow.id.desc())
        if not with_trials:
            query = query.where(RunRow.search_id.is_(None))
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
            try:
                self._end_from(run_id, state, now)
            except StorageError as error:
                # Nothing is lost: the files are in the run folder, and the next look tries again.
                self._change(
                    run_id,
                    reason=f"The run has ended, and its result cannot be stored yet. "
                    f"{error.detail}",
                    next_step=error.next_step,
                )
            return
        changed = state.value != row.state
        if row.code == OUT_OF_MONEY and state in (RunState.RUNNING, RunState.PAUSED):
            if changed:  # The reason is the budget, and `compute` does not know it.
                self._change(run_id, state=state.value, started_at=now.started_at)
        elif changed or now.reason != row.reason:
            self._change(
                run_id,
                state=state.value,
                reason=now.reason,
                next_step=now.next_step,
                started_at=now.started_at,
            )
        if changed and state is RunState.PAUSED:
            self._settle(run_id, now.gpu_seconds)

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

    def samples(self, run_id: str, *, newest: int = SAMPLES_AT_ONCE) -> list[RewardSample]:
        """Reinforcement tuning: the newest answers that the worker kept, with their grades.
        They hold text of the customer's rows, so they are locked with the run."""
        row = self.row(run_id)
        try:
            data = read_file(self.files_of_project(row.project_id), self.folder(run_id).samples)
        except FileNotFoundError:
            return []
        found = []
        for line in data.decode("utf-8", errors="replace").splitlines()[-newest:]:
            with contextlib.suppress(ValueError):  # a worker that was stopped in a line
                found.append(RewardSample.model_validate_json(line))
        return found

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

    def pause(self, run_id: str, *, by_search: bool = False) -> Run:
        self._leave_trials_alone(run_id, by_search)
        return self._steer(run_id, "paused", self._compute.pause, {RunState.RUNNING})

    def resume(self, run_id: str, *, by_search: bool = False) -> Run:
        """Go on from the last checkpoint. Refused when the run could not work any more."""
        self._leave_trials_alone(run_id, by_search)
        run = self.get_run(run_id)
        self._need(run, "resumed", RESUMABLE)
        row = self.row(run_id)
        self.check_line(row.project_id, row.line_id)
        try:
            self._compute.get_run(run_id)
        except Exception as error:
            if problem_of(error) is None:
                raise
            raise RunStateError(
                "This run never began, so there is nothing to go on from.",
                next_step="Start it again from its run file.",
            ) from None
        self._check_models(row, run.spec)
        self._files_of(row, run.spec)
        for number, stage in enumerate(run.spec.stages):
            check_dataset(stage, number, self._datasets)
        self._hold(row, running=True)
        files, folder = self.files_of_project(row.project_id), self.folder(run_id)
        # The worker of a failed run goes on in its own folder, which was locked at the end.
        unlock_run(files, folder)
        try:
            return self._steer(run_id, "resumed", self._compute.resume, RESUMABLE)
        except Exception:
            if RunState(self.row(run_id).state) in FINAL:
                lock_run(files, folder)
            raise

    def cancel(self, run_id: str, *, by_search: bool = False) -> Run:
        self._leave_trials_alone(run_id, by_search)
        if self._downloads.stop(run_id):
            row = self.row(run_id)
            if RunState(row.state) in FINAL:
                self._security.audit.record(
                    "training.run_cancelled", "run", run_id, {}, project_id=row.project_id
                )
                return to_run(row)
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
        states: Collection[RunState],
    ) -> Run:
        run = self.get_run(run_id)
        self._need(run, verb, states)
        self._security.audit.record(
            f"training.run_{verb}", "run", run_id, {}, project_id=run.project_id
        )
        now = call(run_id)
        if verb == "resumed":
            # A failed run is open again.
            artifacts.release(RUN_FILES, run_id)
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

    def _leave_trials_alone(self, run_id: str, by_search: bool) -> None:
        """Only the search knows how much of its budget is left."""
        if self.row(run_id).search_id is not None and not by_search:
            raise RunStateError(
                "This run is a trial of a search, so it cannot be changed alone.",
                next_step="Pause, resume or cancel the search. You can also open the launch "
                "screen with the settings of this trial, and start a run of its own.",
            )

    @staticmethod
    def _need(run: Run, verb: str, states: Collection[RunState]) -> None:
        if run.state not in states:
            raise RunStateError(f"This run is {run.state.value}, so it cannot be {verb}.")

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
        with db.read_session() as session:
            found = session.get(RunRow, run_id)
            project_id = None if found is None else found.project_id
        # On a team server the files lie with the project, in its folder and under its key (NFR-4).
        with artifacts.working_for(project_id):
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
            for file in files:
                artifacts.use(
                    file["digest"].removeprefix("sha256:"),
                    RUN_FILES,
                    run_id,
                    label=row.name,
                    file_name=file["name"],
                    project_id=row.project_id,
                )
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
            if row.search_id is None:  # Nobody else has to do something with a trial.
                events.publish(
                    RUN_FINISHED,
                    {
                        "run_id": run_id,
                        "line_id": row.line_id,
                        "project_id": row.project_id,
                        "state": state.value,
                    },
                )
        summary = {
            RunState.SUCCEEDED: f"Training of {row.model_name} is finished.",
            RunState.FAILED: f"Training of {row.model_name} failed.",
            RunState.CANCELLED: f"Training of {row.model_name} was cancelled.",
        }[state]
        if row.search_id is None:
            self._log_line(
                row.line_id,
                run_id,
                outcome,
                summary,
                reason if state is not RunState.SUCCEEDED else None,
            )
        self._lock_files(run_id, row.project_id)
        self._settle(run_id, gpu_seconds)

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
            {
                "name": path.name,
                "digest": f"sha256:{artifacts.put_file(path, 'weights')}",
                "size_bytes": path.stat().st_size,
            }
            for path in [*files, folder.run_file]
        ]

    def result_folder(self, run_id: str) -> Path | None:
        """Where the files of `result_files` are."""
        return _result_folder(self.folder(run_id))

    def delete_files(self, run_id: str) -> None:
        """Deletes what is large. The events, the run file and the record stay."""
        folder = self.folder(run_id)
        with db.session() as session:
            session.execute(sa.update(RunRow).where(RunRow.id == run_id).values(result_files=[]))
            artifacts.release(RUN_FILES, run_id)
        for path in parts_of(folder):
            shutil.rmtree(path, ignore_errors=True)

    def on_version_files_deleted(self, group: Sequence[EngineEvent]) -> None:
        """The registry deleted the files of the version that a run made, by a time limit or by a
        person (#197, #170). The run lets go of its copies too. One that fails does not hold up
        the others."""
        for event in group:
            run_id = event.data.get("run_id")
            try:
                if isinstance(run_id, str):
                    self.let_go_of_result(run_id, str(event.data.get("version_id", "")))
            except Exception:
                log.exception("The run %s still has the files of its version", run_id)

    def let_go_of_result(self, run_id: str, version_id: str) -> None:
        """Deletes the weights that the run gave the registry, in the file store and in the run
        folder. The run, its settings, its curves and its record stay."""
        try:
            row = self.row(run_id)
        except RunNotFoundError:
            return
        if not row.result_files:
            return
        folder = self.folder(run_id)
        place = _result_folder(folder)
        with db.session() as session:
            session.execute(sa.update(RunRow).where(RunRow.id == run_id).values(result_files=[]))
            artifacts.release(RUN_FILES, run_id)
            self._security.audit.record(
                "training.result_files_deleted",
                "run",
                run_id,
                {"files": len(row.result_files), "version_id": version_id},
                result=AuditResult.SUCCEEDED,
                project_id=row.project_id,
                actor=THE_APP,
                session=session,
            )
        for file in row.result_files:
            digest = str(file["digest"]).removeprefix("sha256:")
            if artifacts.exists(digest) and not artifacts.users(digest):
                with contextlib.suppress(artifacts.FileInUseError, artifacts.FileMissingError):
                    artifacts.delete(digest)
            is_weights = file["name"] != folder.run_file.name  # the settings stay
            if place is not None and is_weights and (found := find_file(place / str(file["name"]))):
                found.unlink(missing_ok=True)

    def forget(self, run_id: str) -> None:
        """Deletes a run that has done nothing yet."""
        with db.session() as session:
            session.execute(sa.delete(RunRow).where(RunRow.id == run_id))
            artifacts.release(RUN_FILES, run_id)
        shutil.rmtree(self.folder(run_id).path, ignore_errors=True)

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


class _Begin(BaseModel):
    """Where a fork begins."""

    run_id: str
    stage: int
    parent: Parent


@dataclass(frozen=True, slots=True)
class ServerState:
    step: str | None = None
    connected: bool = True
    expected_start: datetime | None = None
    interruptions: int = 0


class _StartWith(BaseModel):
    """What the start of a run needs beside its run file. Kept with the run, because the engine
    can end during a download."""

    override: Override | None = None
    begin: _Begin | None = None
    max_seconds: int | None = None
    """For a trial: what is left of the budget of its search."""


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
    done = find_all(folder.adapter, "stage-*/nx_adapter.json")
    if done:
        return done[-1].parent
    newest = best = None
    for event in EventReader(folder.events).read():
        if event.type == "checkpoint" and (path := folder.resolve(event.path)).is_dir():
            newest = path
            best = path if event.best else best
    return best or newest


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
        estimate_id=row.estimate_id,
        verdict_id=row.verdict_id,
    )


def changes_of(row: RunRow) -> Mapping[str, Any]:
    return dict(row.changes)
