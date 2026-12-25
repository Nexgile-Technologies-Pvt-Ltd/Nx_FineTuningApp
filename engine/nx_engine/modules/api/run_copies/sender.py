"""Takes the runs to the tool of their project, and tries again later when it is down.

Training never waits for this. The events of a run stay in its own file, so the only thing to remember is how
far a tool is, and nothing is lost while it is away.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

import httpx
import sqlalchemy as sa

from nx_engine.contracts.evaluation import (
    RUN_FINISHED_TOPIC,
    Evaluation,
    EvaluationError,
)
from nx_engine.contracts.evaluation import RunState as TestState
from nx_engine.contracts.projects import (
    LineEvent,
    ModelLine,
    Outcome,
    Project,
    Projects,
    Stage,
    Trigger,
    TriggerKind,
)
from nx_engine.contracts.registry import TOPIC_STATUS_CHANGED, Registry, Version
from nx_engine.contracts.security import (
    Actor,
    ActorKind,
    AuditCategory,
    Security,
    SecurityError,
)
from nx_engine.contracts.training import RUN_FINISHED, Run, RunState, Training
from nx_engine.core import db, events, registry
from nx_engine.core.errors import NotAvailableError
from nx_engine.core.types import ContractModel, UtcDatetime, utc_now
from nx_engine.modules.api.models import RunCopyRow, TargetRow

from . import facts
from .mlflow import MlflowTool
from .targets import (
    SCREEN,
    RunCopyParts,
    RunTarget,
    Targets,
    forget_problem,
    leads_outside,
    need_row,
    note_problem,
    secret_name,
    sends_of,
)
from .tool import (
    NAMES,
    ROWS_AT_ONCE,
    Kind,
    Line,
    Parcel,
    Progress,
    Remote,
    RunGoneError,
    RunHead,
    Tool,
    ToolError,
    Trouble,
)
from .wandb import WandbTool

log = logging.getLogger(__name__)

LOOK_EVERY = 15.0
"""(proposed) Seconds between two looks at the runs."""
STILL_HERE_AFTER = timedelta(minutes=1)
"""(proposed) Weights & Biases calls a run crashed that says nothing for some minutes."""

CHANGED = "api.run_copies_changed"
"""The topic for screens, with `project_id`."""

FINAL = frozenset({RunState.SUCCEEDED, RunState.FAILED, RunState.CANCELLED})
THE_APP = Actor(kind=ActorKind.SYSTEM, name="Nx FineTuningApp")


class _TargetGoneError(Exception):
    """The user has just removed the tool, or chosen another one."""


class RunCopy(ContractModel):
    """The copy of one run in the tool."""

    run_id: str
    run_name: str
    line_id: str
    line_name: str
    state: RunState
    url: str
    is_complete: bool
    """Everything that the app has so far has arrived. The numbers after the last checkpoint wait for the
    next one."""
    is_gone: bool
    points: int
    notes: Sequence[str]
    """What is different there, in words."""
    changed_at: UtcDatetime


@dataclass(frozen=True, slots=True)
class Target:
    """A copy of the row, for work outside the database."""

    id: str
    project_id: str
    kind: Kind
    address: str
    place: str
    user_name: str | None
    has_key: bool
    sends: RunCopyParts
    runs_from: datetime | None
    outside_confirmed: bool


@dataclass(frozen=True, slots=True)
class Copy:
    remote: Remote
    progress: Progress
    is_gone: bool
    changed_at: datetime


class Sender:
    def __init__(self, now: Callable[[], datetime] = utc_now) -> None:
        self.targets = Targets(wake=self.wake)
        self._now = now
        self._wake = threading.Event()
        self._closed = threading.Event()
        self._thread: threading.Thread | None = None
        self._ends: list[Callable[[], None]] = []
        self._looked_at: set[tuple[str, RunState, datetime | None]] = set()
        """Runs that have ended and have arrived whole, with the results that were there then. A failed run
        can be resumed, and then it ends again at another time."""
        self._one_at_a_time = threading.Lock()

    # --- the thread --------------------------------------------------------------------

    def start(self) -> None:
        self._closed.clear()
        self._ends = [
            events.subscribe([RUN_FINISHED], lambda _group: self.wake()),
            events.subscribe(
                [RUN_FINISHED_TOPIC, TOPIC_STATUS_CHANGED], lambda _group: self._again()
            ),
        ]
        self._thread = threading.Thread(target=self._work, name="run-copies", daemon=True)
        self._thread.start()

    def close(self) -> None:
        for end in self._ends:
            end()
        self._closed.set()
        self._wake.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(5.0)

    def wake(self) -> None:
        self._wake.set()

    def _again(self) -> None:
        """A test has ended, so a run that was complete may have new results."""
        self._looked_at.clear()
        self.wake()

    def _work(self) -> None:
        while not self._closed.is_set():
            self._wake.clear()
            try:
                self.look()
            except Exception:
                if self._closed.is_set():
                    return  # the workspace is closing
                log.exception("The copies of runs could not be sent")
            self._wake.wait(LOOK_EVERY)

    def check(self, project_id: str) -> RunTarget:
        """Ask the tool at once, whatever the next turn was, and then send what waits."""
        with db.read_session() as session:
            target = _target(need_row(session, project_id))
        try:
            with _connect(target) as line:
                _tool(line, target).check()
        except ToolError as error:
            self._has_problem(target, error)
        else:
            self._has_no_problem(target)
            self.wake()
        return self.targets.need(project_id)

    # --- one look ------------------------------------------------------------------------

    def look(self) -> None:
        """Send what is new, for each project whose turn it is."""
        with self._one_at_a_time:
            now = self._now()
            with db.read_session() as session:
                rows = session.scalars(sa.select(TargetRow).where(TargetRow.is_on)).all()
                targets = [
                    _target(row) for row in rows if not (row.next_try_at and row.next_try_at > now)
                ]
            for target in targets:
                if self._closed.is_set():
                    return
                self._serve(target)

    def _serve(self, target: Target) -> None:
        try:
            work = self._due(target)
            if work:
                with _connect(target) as line:
                    tool = _tool(line, target)
                    for run, model_line, project in work:
                        self._deliver(tool, target, run, model_line, project)
        except _TargetGoneError:
            return
        except ToolError as error:
            self._has_problem(target, error)
        else:
            self._has_no_problem(target)

    def _due(self, target: Target) -> list[tuple[Run, ModelLine, Project]]:
        """The runs that may have something new. Those at work come first."""
        training = _if_there(Training)
        if training is None:
            return []
        projects = registry.get(Projects)
        project = projects.get(target.project_id)
        found = [
            (run, line, project)
            for line in projects.list_lines(target.project_id, include_archived=True)
            for run in training.list_runs(line.id)
            if _end_of(run) not in self._looked_at
            and (
                target.runs_from is None or run.ended_at is None or run.ended_at > target.runs_from
            )
        ]
        return sorted(found, key=lambda it: (it[0].state in FINAL, it[0].created_at))

    # --- one run ---------------------------------------------------------------------------

    def _deliver(
        self, tool: Tool, target: Target, run: Run, line: ModelLine, project: Project
    ) -> None:
        copy = self._copy(target, run.id)
        if copy is not None and copy.is_gone:
            return
        try:
            if copy is None:
                copy = self._first(tool, target, run)
            self._send(tool, target, copy, run, line, project)
        except RunGoneError:
            if copy is not None:
                self._store(target, run, copy.remote, copy.progress, is_gone=True)
        else:
            if run.state in FINAL:
                self._looked_at.add(_end_of(run))

    def _first(self, tool: Tool, target: Target, run: Run) -> Copy:
        name = f"{run.spec.name} (made-up data)" if run.sample else run.spec.name
        remote = tool.open(RunHead(run_id=run.id, name=name, created_at=run.created_at))
        self._store(target, run, remote, Progress(), is_new=True)
        return Copy(remote, Progress(), is_gone=False, changed_at=self._now())

    def _send(
        self,
        tool: Tool,
        target: Target,
        copy: Copy,
        run: Run,
        line: ModelLine,
        project: Project,
    ) -> None:
        remote, progress = copy.remote, copy.progress
        version = _version(run.id)
        settings = facts.settings_of(run) if target.sends.settings else None
        links = (
            facts.links_of(run, line=line.name, project=project.name, version=version)
            if target.sends.links
            else None
        )
        about = _digest([settings, links])
        ended = run.state in FINAL
        results = None
        if target.sends.results and ended:
            results = _results(run, version)
        after = _digest(asdict(results)) if results else ""

        rows: Sequence[facts.Row] = ()
        last_seq = progress.after_seq
        if target.sends.metrics:
            new = registry.get(Training).events(run.id, after_seq=progress.after_seq)
            new = facts.ready(new, all_of_them=ended)
            rows = facts.rows_of(new, len(run.spec.stages))
            last_seq = new[-1].seq if new else last_seq
        parts = [rows[at : at + ROWS_AT_ONCE] for at in range(0, len(rows), ROWS_AT_ONCE)] or [()]
        for number, part in enumerate(parts):
            is_last = number == len(parts) - 1
            fresh = progress.copy()
            _note_rows(fresh, part)
            # The state goes last. A run that is "finished" while its numbers still come would mislead.
            state = run.state if is_last or not ended else RunState.RUNNING
            has_new = fresh.about != about and (settings or links)
            parcel = Parcel(
                state=state,
                ended_at=run.ended_at if state in FINAL else None,
                rows=part,
                settings=settings if has_new else None,
                links=links if has_new else None,
                results=results if is_last and after != fresh.results else None,
            )
            if not (part or has_new or parcel.results or state.value != fresh.state):
                if not ended and self._now() - copy.changed_at > STILL_HERE_AFTER:
                    tool.still_here(remote)
                    self._store(target, run, remote, fresh)
                return
            tool.send(remote, parcel, fresh)
            fresh.after_seq = last_seq if is_last else part[-1].seq
            fresh.points += sum(len(row.values) for row in part)
            fresh.state = state.value
            fresh.about = about
            if is_last:
                fresh.results = after
            self._store(target, run, remote, fresh)
            progress = fresh
            if self._closed.is_set():
                return

    # --- what the app remembers -----------------------------------------------------------------

    def _copy(self, target: Target, run_id: str) -> Copy | None:
        with db.read_session() as session:
            row = session.get(RunCopyRow, run_id)
            if row is None or row.target_id != target.id:
                return None
            return Copy(
                Remote(id=row.remote_id, place=row.remote_place, url=row.url),
                Progress(**row.progress),
                is_gone=row.is_gone,
                changed_at=row.changed_at,
            )

    def _store(
        self,
        target: Target,
        run: Run,
        remote: Remote,
        progress: Progress,
        *,
        is_new: bool = False,
        is_gone: bool = False,
    ) -> None:
        with db.session() as session:
            if session.get(TargetRow, target.id) is None:
                raise _TargetGoneError
            session.merge(
                RunCopyRow(
                    run_id=run.id,
                    target_id=target.id,
                    project_id=run.project_id,
                    line_id=run.line_id,
                    remote_id=remote.id,
                    remote_place=remote.place,
                    url=remote.url,
                    progress=asdict(progress),
                    is_gone=is_gone,
                    changed_at=self._now(),
                )
            )
            _tell_screens(run.project_id)
            if is_new:
                registry.get(Security).audit.record(
                    "api.run_copy_started",
                    "run",
                    run.id,
                    {
                        "tool": target.kind.value,
                        "place": remote.place[:200],
                        **target.sends.model_dump(),
                    },
                    project_id=run.project_id,
                    category=AuditCategory.JOB,
                    actor=THE_APP,
                    session=session,
                )

    def _has_no_problem(self, target: Target) -> None:
        with db.session() as session:
            row = session.get(TargetRow, target.id)
            if row is not None and row.trouble is not None:
                forget_problem(row)
                _tell_screens(target.project_id)

    def _has_problem(self, target: Target, error: ToolError) -> None:
        with db.session() as session:
            row = session.get(TargetRow, target.id)
            if row is None:
                return
            is_new = note_problem(row, error, self._now())
            _tell_screens(target.project_id)
        log.info("Copies of runs wait: %s", error.trouble.value)
        if is_new:
            self._tell(target, error)

    def _tell(self, target: Target, error: ToolError) -> None:
        """One line in the log of each model line that has a run at work."""
        training = _if_there(Training)
        projects = registry.get(Projects)
        for line in projects.list_lines(target.project_id) if training else ():
            assert training is not None
            if all(run.state in FINAL for run in training.list_runs(line.id)):
                continue
            with suppress(Exception):  # the note is not worth more than the next try
                projects.log(
                    line.id,
                    LineEvent(
                        stage=Stage.TRAIN,
                        summary=f"The copies of runs do not reach {NAMES[target.kind]}. Training goes on.",
                        trigger=Trigger(kind=TriggerKind.SCHEDULE, name="Copies of runs"),
                        outcome=Outcome.INFO,
                        result_path=f"{SCREEN}?project={target.project_id}",
                        reason=error.detail,
                    ),
                )

    # --- for the screen ----------------------------------------------------------------------

    def copies(self, project_id: str) -> list[RunCopy]:
        """The newest first."""
        training = _if_there(Training)
        lines = {
            it.id: it.name
            for it in registry.get(Projects).list_lines(project_id, include_archived=True)
        }
        with db.read_session() as session:
            query = sa.select(RunCopyRow).where(RunCopyRow.project_id == project_id)
            rows = session.scalars(query.order_by(RunCopyRow.run_id.desc())).all()
        runs = {
            run.id: run
            for line_id in {row.line_id for row in rows} & lines.keys()
            for run in (training.list_runs(line_id) if training else ())
        }
        found = []
        for row in rows:
            run = runs.get(row.run_id)
            if run is None:
                continue  # deleted in the app since then
            progress = Progress(**row.progress)
            found.append(
                RunCopy(
                    run_id=run.id,
                    run_name=run.spec.name,
                    line_id=run.line_id,
                    line_name=lines[run.line_id],
                    state=run.state,
                    url=row.url,
                    is_complete=progress.state == run.state.value,
                    is_gone=row.is_gone,
                    points=progress.points,
                    notes=progress.notes,
                    changed_at=row.changed_at,
                )
            )
        return found


# --- small helpers --------------------------------------------------------------------------


def _tell_screens(project_id: str) -> None:
    events.publish(CHANGED, {"project_id": project_id}, latest=project_id)


def _end_of(run: Run) -> tuple[str, RunState, datetime | None]:
    return run.id, run.state, run.ended_at


def _connect(target: Target) -> Line:
    security = registry.get(Security)
    try:
        # A name can lead to another computer than on the day when the user confirmed it.
        if not target.outside_confirmed and leads_outside(security.egress, target.address):
            raise ToolError(
                Trouble.ADDRESS,
                f"The address of {NAMES[target.kind]} now leads outside your network, and nobody confirmed that.",
                "Open the settings below, and confirm that the runs may leave your company, or change the address.",
            )
        auth: httpx.Auth | None = None
        if target.has_key:
            key = security.secrets.get(secret_name(target.project_id)).reveal()
            if target.kind is Kind.WANDB:
                auth = httpx.BasicAuth("api", key)
            elif target.user_name:
                auth = httpx.BasicAuth(target.user_name, key)
            else:
                auth = _Bearer(key)
    except SecurityError as error:
        trouble = Trouble.ADDRESS if hasattr(error, "refusal") else Trouble.KEY
        raise ToolError(trouble, error.detail, error.next_step) from None
    return Line(security.egress, target.kind, target.address, auth, mask=security.secrets.mask)


class _Bearer(httpx.Auth):
    def __init__(self, key: str) -> None:
        self._key = key

    def auth_flow(self, request: httpx.Request) -> Iterator[httpx.Request]:  # type: ignore[override]
        request.headers["Authorization"] = f"Bearer {self._key}"
        yield request


def _tool(line: Line, target: Target) -> Tool:
    if target.kind is Kind.MLFLOW:
        return MlflowTool(line, target.place)
    return WandbTool(line, target.place)


def _target(row: TargetRow) -> Target:
    return Target(
        id=row.id,
        project_id=row.project_id,
        kind=Kind(row.kind),
        address=row.address,
        place=row.place,
        user_name=row.user_name,
        has_key=row.has_key,
        sends=sends_of(row),
        runs_from=row.runs_from,
        outside_confirmed=row.outside_confirmed_at is not None,
    )


def _note_rows(progress: Progress, rows: Sequence[facts.Row]) -> None:
    """Say what the tool shows differently from the app."""
    for row in rows:
        for name in row.missing:
            _note_once(
                progress,
                f"“{name}” was not a number",
                f"at step {row.step:,}. The tool leaves out such steps, as the app does.",
            )
        part = next(iter([*row.values, *row.missing]), "").rpartition("/")[0]
        if row.step <= progress.farthest.get(part, 0):
            _note_once(
                progress,
                "Some steps were trained twice",
                f"from step {row.step:,} on, because the run stopped after its last checkpoint. The app shows the "
                "later numbers, and the tool has both.",
            )
        progress.farthest[part] = max(row.step, progress.farthest.get(part, 0))


def _note_once(progress: Progress, what: str, more: str) -> None:
    if not any(note.startswith(what) for note in progress.notes):
        progress.note(f"{what} {more}")


def _version(run_id: str) -> Version | None:
    versions = _if_there(Registry)
    return versions.find_by_run(run_id) if versions else None


def _results(run: Run, version: Version | None) -> facts.Results:
    record = registry.get(Training).record(run.id)
    tests: list[facts.TestOfTheModel] = []
    gate = None
    evaluation = _if_there(Evaluation)
    if version is not None and evaluation is not None:
        names: dict[str, str] = {}
        for test in reversed(evaluation.list_runs(run.line_id, version_id=version.id)):
            if test.state is not TestState.SUCCEEDED:
                continue
            if test.test_set_id not in names:
                with suppress(EvaluationError):
                    names[test.test_set_id] = evaluation.get_test_set(test.test_set_id).name
            name = names.get(test.test_set_id, "tests")
            tests.append(facts.TestOfTheModel(name=name, run=test))
        if tests:
            gate = evaluation.gate(version.id).status.value
    return facts.results_of(record, tests, gate=gate)


def _if_there[C](contract: type[C]) -> C | None:
    """None when this module is switched off in the app."""
    try:
        return registry.get(contract)
    except NotAvailableError:
        return None


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:16]
