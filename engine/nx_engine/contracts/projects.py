"""What the `projects` module offers the other modules.

Other modules mostly need three calls:

    projects.get(project_id)          the project, or ProjectNotFoundError
    projects.get_line(line_id)        the model line, or LineNotFoundError
    projects.log(line_id, event)      one entry in the run log of that line

A module that owns a stage, or that keeps anything for a model line, also
registers a `LineParticipant`. The pipeline screen asks the participants for the
state of their stage each time it is shown. It never stores a copy, so the
diagram and the module cannot disagree.

Times are UTC. Money is whole millionths of the currency unit.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable


class Stage(StrEnum):
    """The eight steps in docs/images/model-line-lifecycle.png, in order."""

    CONNECT = "connect"
    CURATE = "curate"
    BUILD_DATASET = "build_dataset"
    TRAIN = "train"
    EVALUATE = "evaluate"
    APPROVE = "approve"
    SERVE = "serve"
    MONITOR = "monitor"


class StageState(StrEnum):
    NOT_STARTED = "not_started"
    WAITING = "waiting"
    """Something has to happen first. `StageStatus.reason` says what."""
    RUNNING = "running"
    NEEDS_ATTENTION = "needs_attention"
    FAILED = "failed"
    DONE = "done"
    OUT_OF_DATE = "out_of_date"
    """It was done, and then an earlier stage changed."""
    NOT_AVAILABLE = "not_available"
    """The module behind this stage is turned off. This is not a failure."""


class TriggerKind(StrEnum):
    """What started a run (WS-5)."""

    USER = "user"
    SCHEDULE = "schedule"
    DOCUMENT_CHANGE = "document_change"
    API = "api"


class Outcome(StrEnum):
    STARTED = "started"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    """The app or the computer stopped while this ran."""
    INFO = "info"
    """Something worth knowing that is not a run, such as a rename."""


class LineAction(StrEnum):
    """What a user wants to do to a model line, or to a whole project."""

    ARCHIVE = "archive"
    DELETE = "delete"


class ProjectsError(Exception):
    """Every error names a stable code, a plain sentence and a next step."""

    code = "projects.error"
    next_step = "Try again. If it happens again, look at the run log."

    def __init__(self, detail: str, *, next_step: str | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        if next_step is not None:
            self.next_step = next_step


class ProjectNotFoundError(ProjectsError):
    code = "projects.project_not_found"
    next_step = "Go back to the list of projects and choose one that is there."


class LineNotFoundError(ProjectsError):
    code = "projects.line_not_found"
    next_step = "Go back to the project and choose a model line that is there."


class LineArchivedError(ProjectsError):
    """An archived line is read-only."""

    code = "projects.line_archived"
    next_step = "Restore the model line first, then try again."


class NameTakenError(ProjectsError):
    """Two model lines of one project, or two projects, would have the same name."""

    code = "projects.name_taken"
    status = 409


class NameNotValidError(ProjectsError):
    code = "projects.name_not_valid"
    status = 422
    next_step = "Type a name with at least one letter or digit, and at most 200 characters."


class WrongNameError(ProjectsError):
    """The name typed to confirm a deletion is not the name of the thing."""

    code = "projects.wrong_name"
    status = 422
    next_step = "Type the name exactly as it is shown."


class InUseError(ProjectsError):
    """Something is still running or live, so this cannot be archived or deleted now."""

    code = "projects.in_use"
    status = 409


@dataclass(frozen=True, slots=True, kw_only=True)
class Budget:
    amount_micros: int
    currency: str
    """ISO 4217 code, for example USD."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Project:
    id: str
    name: str
    business_unit: str
    owner_name: str
    """Plain text. There is no login and no member list in R1."""
    cost_centre: str | None = None
    budget: Budget | None = None
    data_folder: str | None = None
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None = None
    is_sample: bool = False
    """True for the practice project of the guide. Everything in it is made up: say so on your
    screens, leave it out of sums over all projects, and let nothing of it go live."""

    @property
    def is_archived(self) -> bool:
        return self.archived_at is not None


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelLine:
    id: str
    project_id: str
    name: str
    task_description: str
    owner_name: str
    stage: Stage
    """The stage the line has reached. The state inside it is in `StageStatus`."""
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None = None

    @property
    def is_archived(self) -> bool:
        """True when the line itself is archived. A line in an archived project is
        read-only too, so ask `require_writable` before you change something."""
        return self.archived_at is not None


@dataclass(frozen=True, slots=True, kw_only=True)
class Trigger:
    kind: TriggerKind
    name: str
    """Who or what, in words: "Dana", "Every Monday 02:00", "claims-policy.pdf changed"."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LineEvent:
    """What a module passes to `log`.

    Send one event when a run starts and one when it ends, with the same
    `run_id`. The run log shows them as one run.
    """

    stage: Stage
    summary: str
    """One plain sentence. No document text, prompts or secrets."""
    trigger: Trigger
    outcome: Outcome = Outcome.INFO
    run_id: str | None = None
    """Your own ID for the run. It ties the start and the end together."""
    job_id: str | None = None
    result_path: str | None = None
    """The screen that shows the result, for example "/evaluation/runs/<id>"."""
    reason: str | None = None
    """Why it failed, was cancelled or was interrupted, in words a user can act on."""
    details: Mapping[str, str | int | bool | None] = field(default_factory=dict)
    at: datetime | None = None
    """When it happened, in UTC. Left out, it is the time of the call."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LogEntry:
    id: str
    line_id: str
    project_id: str
    event: LineEvent
    at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class ActiveRun:
    run_id: str
    name: str
    job_id: str | None = None
    started_at: datetime | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class StageStatus:
    """The state of one stage of one line, straight from the module that owns it."""

    stage: Stage
    state: StageState
    reason: str
    """Why it is in this state, in one sentence."""
    next_step: str | None = None
    screen_path: str | None = None
    """The screen of this stage, for example "/datasets?line=<id>"."""
    changed_at: datetime | None = None
    """The last time the result of this stage changed. A later stage with an
    older result is shown as out of date."""
    active_runs: Sequence[ActiveRun] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class LineBlocker:
    """A reason why a line cannot be archived or deleted now."""

    reason: str
    next_step: str
    job_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class LineHolding:
    """Something a module keeps for a line. Shown before a line is deleted."""

    kind: str
    """In words and in the plural, for example "dataset versions"."""
    count: int
    kept_because: str | None = None
    """Set when it stays after the line is deleted, for example because another
    line uses the dataset. None means that it will be deleted."""


@runtime_checkable
class LineParticipant(Protocol):
    """Registered by every module that owns a stage or keeps data for a line."""

    @property
    def module(self) -> str: ...

    @property
    def stages(self) -> Sequence[Stage]:
        """The stages this module answers for. Empty if it only keeps data."""
        ...

    def stage_status(self, line_id: str, stage: Stage) -> StageStatus: ...

    def blockers(self, line_id: str, action: LineAction) -> Sequence[LineBlocker]:
        """For example a running job, or a live endpoint that must be stopped first."""
        ...

    def holdings(self, line_id: str) -> Sequence[LineHolding]: ...

    def delete_line(self, line_id: str) -> None:
        """Delete what this module keeps for the line, except what `holdings` said stays.

        It may be called twice for one line: when another module fails, the user
        tries again. Nothing left to delete is not an error."""
        ...


@runtime_checkable
class ProjectParticipant(Protocol):
    """Registered by every module that keeps data for a project as a whole, such as
    its sources or its keys. One class can be this and a `LineParticipant`."""

    @property
    def module(self) -> str: ...

    def project_blockers(self, project_id: str, action: LineAction) -> Sequence[LineBlocker]: ...

    def project_holdings(self, project_id: str) -> Sequence[LineHolding]: ...

    def delete_project(self, project_id: str) -> None:
        """Called after `delete_line` of each line. The same rules apply."""
        ...


class CountedUnit(StrEnum):
    """What a step of the data work counts."""

    DOCUMENT = "document"
    PASSAGE = "passage"
    ROW = "row"


@dataclass(frozen=True, slots=True, kw_only=True)
class RowScope:
    """Which data is meant."""

    project_id: str
    line_id: str
    version_id: str | None = None
    """A dataset version. None means everything that the line has now."""


@dataclass(frozen=True, slots=True, kw_only=True)
class StepLoss:
    """Items that a step left out for one reason."""

    id: str
    """Stable, for example `copy`."""
    reason: str
    """Why, as a short sentence without a full stop, for example "Copy of another document"."""
    count: int


@dataclass(frozen=True, slots=True, kw_only=True)
class RowStep:
    """One step from documents to approved rows. It counts one unit from its start to its end.

    Count an item that was left out for two reasons once, under the first of them. `lost_items`
    names both. What stays is `start` without the losses, so the numbers always add up.
    """

    id: str
    """Stable and unique in the module, for example `documents`."""
    stage: Stage
    title: str
    """What the step does, for example "Remove copies"."""
    unit: CountedUnit
    start: int
    """How many items came in."""
    losses: Sequence[StepLoss] = ()
    screen_path: str | None = None
    """The screen that shows what stays."""

    @property
    def left(self) -> int:
        return self.start - sum(loss.count for loss in self.losses)


@dataclass(frozen=True, slots=True, kw_only=True)
class LostItem:
    """One item that was left out."""

    id: str
    name: str
    """For example the name of the document. Never the text of a blind test case."""
    reasons: Sequence[str]
    """Every reason, the one that counts first."""
    screen_path: str | None = None


@runtime_checkable
class StepParticipant(Protocol):
    """Registered by the modules between a document and an approved row: `sources`,
    `curation` and `datasets`. One class can be this and a `LineParticipant`."""

    @property
    def module(self) -> str: ...

    def row_steps(self, scope: RowScope) -> Sequence[RowStep]:
        """The steps of this module in their order. Be quick: a screen waits for it."""
        ...

    def lost_items(
        self, scope: RowScope, step_id: str, loss_id: str, *, after: str | None, limit: int
    ) -> Sequence[LostItem]:
        """The items behind one loss, in a fixed order. `after` is the ID of the last one shown."""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class MeasuredSpeed:
    """How fast a build answered on one device."""

    tokens_per_second: float
    """Output tokens of one answer at a time."""
    device: str
    """In words that are the same for the same hardware, for example "NVIDIA A10G, 24 GB".
    Speeds on two devices are shown, and never ranked."""
    measured_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class Build:
    """A version of a model line in one precision (SRV-8, VIS-4). Its scores come from
    `evaluation`, so they are not in here."""

    version_id: str
    original_version_id: str
    """The version that it was made from. The original names itself."""
    bits: int
    """16, 8 or 4."""
    method: str | None = None
    """How the weights were made smaller, for example "AWQ" or "GGUF Q4_K_M"."""
    memory_bytes: int | None = None
    """What the model needs while it answers. None means not measured."""
    memory_is_measured: bool = False
    """False means that it was calculated."""
    speed: MeasuredSpeed | None = None


@runtime_checkable
class BuildParticipant(Protocol):
    """Registered by the module that makes smaller builds: `serving`. One class can be this
    and a `LineParticipant`."""

    @property
    def module(self) -> str: ...

    def builds(self, line_id: str) -> Sequence[Build]:
        """Every original that has a smaller build, and those builds, tested or not. Leave out
        builds that failed to be made. Be quick: a screen waits for it."""
        ...


type Participant = LineParticipant | ProjectParticipant | StepParticipant | BuildParticipant


@runtime_checkable
class Projects(Protocol):
    def get(self, project_id: str) -> Project:
        """Raises ProjectNotFoundError."""
        ...

    def get_line(self, line_id: str) -> ModelLine:
        """Raises LineNotFoundError. Archived lines are returned too."""
        ...

    def log(self, line_id: str, event: LineEvent) -> LogEntry:
        """Add one entry to the run log. Allowed on an archived line, so that the
        end of a run is never lost. Raises LineNotFoundError."""
        ...

    def list_projects(self, *, include_archived: bool = False) -> Sequence[Project]:
        """All projects, oldest first. Screens use `GET /api/v1/projects`, which has pages."""
        ...

    def list_lines(self, project_id: str, *, include_archived: bool = False) -> Sequence[ModelLine]:
        """The lines of one project, and never those of another. Raises ProjectNotFoundError."""
        ...

    def require_writable(self, line_id: str) -> ModelLine:
        """Call this before you change anything for a line. Raises LineArchivedError
        when the line or its project is archived, and LineNotFoundError."""
        ...

    def register(self, participant: Participant) -> None:
        """Call this in `start()` of your `service.py`, once for your module: a second call
        replaces the first. One object can be several kinds of participant."""
        ...
