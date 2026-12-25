"""What the ``registry`` module offers the other modules.

The registry is the one place that says which model versions exist, what each one is
made of, and what state it is in. Import this file, never
``nx_engine.modules.registry``.

The calls most modules need:

    registry.register(new_version)                 training, distil: one finished run
    registry.get(version_id)                       everyone
    registry.set_status(version_id, status, ...)   serving, router: after traffic moved
    registry.can_serve(version_id)                 router: may this version get traffic now?
    registry.check_load(version_id, purpose, ...)  serving, evaluation: before every load
    registry.trace(id, direction)                  lineage, both ways

The second interface, ``Gates``, holds back the important steps until a person has decided:

    gates.require(GateRequest(kind=..., ...))      sources, catalogue, datasets, router

The third one, ``Exports``, takes a version from one workspace to another as one file.

Rules a caller can rely on:

* One finished run gives one version. Registering the same run again returns the version
  that is already there.
* What a version is made of never changes after ``register``. Only its status, its
  scores and its health change.
* A line has at most one ``LIVE`` and at most one ``CANARY`` version. The canary takes
  ``traffic_percent`` of the traffic, and the live version takes the rest.
* A version is damaged when one of its files is missing or changed. A damaged version is
  never served, whatever its status says.
* The registry does not move traffic. Serving and the router move it, and call
  ``set_status`` to say so.

Times are UTC.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Protocol, runtime_checkable

from pydantic import Field

from nx_engine.contracts.evaluation import TestSet
from nx_engine.contracts.security import Actor, ActorKind
from nx_engine.core.types import ContractModel

DEFAULT_LIMIT = 50
MAX_LIMIT = 200

MAX_OVERRIDE = timedelta(days=90)
"""The longest time that an override can last."""

#: Topics published on ``core.events``. The data is made by ``as_dict()``.
TOPIC_VERSION_REGISTERED = "registry.version.registered"
TOPIC_STATUS_CHANGED = "registry.version.status_changed"
TOPIC_VERSION_DAMAGED = "registry.version.damaged"
TOPIC_FILES_DELETED = "registry.version.files_deleted"
"""With the ``digests`` of the files and the ``run_id`` beside the data of the version. Who has a copy
of them, such as the run or a converted one, deletes it now."""
TOPIC_HOLD_CHANGED = "registry.version.hold_changed"
TOPIC_GATE_OPENED = "registry.gate.opened"
TOPIC_GATE_DECIDED = "registry.gate.decided"
TOPIC_GATE_CHANGED = "registry.gate.changed"
"""One of two people approved. The gate is still open."""


# Versions


class VersionStatus(StrEnum):
    """The six states of REG-2."""

    CANDIDATE = "candidate"
    """Registered. It takes no traffic."""
    SHADOW = "shadow"
    """Answers copies of requests that no user sees. Not used before R2 (RTR-12)."""
    CANARY = "canary"
    """Takes a part of the traffic of its line while a rollout is under way."""
    LIVE = "live"
    """Takes the traffic of its line, less the part that a canary takes."""
    ROLLBACK_TARGET = "rollback_target"
    """Was live, takes no traffic now, and can be live again in one action."""
    RETIRED = "retired"
    """Out of use. It stays in the registry with its evidence."""


#: States in which a version answers real users.
TAKES_TRAFFIC = frozenset({VersionStatus.CANARY, VersionStatus.LIVE})

#: Every change that is allowed. A canary may also change its share of the traffic.
ALLOWED_CHANGES: Mapping[VersionStatus, frozenset[VersionStatus]] = MappingProxyType(
    {
        VersionStatus.CANDIDATE: frozenset(
            {
                VersionStatus.SHADOW,
                VersionStatus.CANARY,
                VersionStatus.LIVE,
                VersionStatus.RETIRED,
            }
        ),
        VersionStatus.SHADOW: frozenset(
            {
                VersionStatus.CANDIDATE,
                VersionStatus.CANARY,
                VersionStatus.LIVE,
                VersionStatus.RETIRED,
            }
        ),
        VersionStatus.CANARY: frozenset({VersionStatus.CANDIDATE, VersionStatus.LIVE}),
        VersionStatus.LIVE: frozenset({VersionStatus.ROLLBACK_TARGET, VersionStatus.CANDIDATE}),
        VersionStatus.ROLLBACK_TARGET: frozenset({VersionStatus.LIVE, VersionStatus.RETIRED}),
        VersionStatus.RETIRED: frozenset({VersionStatus.CANDIDATE}),
    }
)


class VersionOrigin(StrEnum):
    """How a version came into the registry."""

    RUN = "run"
    """A run that finished."""
    FAILED_RUN = "failed_run"
    """The run failed but left a checkpoint, and a person registered it by hand."""
    IMPORT = "import"
    """Came from outside this workspace."""
    BUILD = "build"
    """The same version with fewer bits (SRV-8), made from ``parent_version_id``. No run trained it.
    It has the base model, the method, the datasets and the files of its original, and needs its
    own tests and its own release."""


class Method(StrEnum):
    """How a version was made. TRN-2, TRN-11, DST-4 and DST-9 name these."""

    SFT_LORA = "sft_lora"
    SFT_QLORA = "sft_qlora"
    SFT_DORA = "sft_dora"
    SFT_FULL = "sft_full"
    DPO = "dpo"
    KTO = "kto"
    ORPO = "orpo"
    GRPO = "grpo"
    CONTINUED_PRETRAINING = "continued_pretraining"
    DISTIL_WRITTEN = "distil_written"
    DISTIL_ON_POLICY = "distil_on_policy"
    OTHER = "other"
    """Say which one in ``NewVersion.settings["method"]``."""


class FileRole(StrEnum):
    ADAPTER = "adapter"
    """LoRA weights, as safetensors."""
    ADAPTER_CONFIG = "adapter_config"
    WEIGHTS = "weights"
    """Full or merged weights, as safetensors. There can be several parts."""
    CONFIG = "config"
    TOKENIZER = "tokenizer"
    RUN_FILE = "run_file"
    OTHER = "other"


class DatasetRole(StrEnum):
    TRAINING = "training"
    PREFERENCE = "preference"
    VALIDATION = "validation"


class ScoreAgainst(StrEnum):
    """The three results of EVL-4. They are never mixed into one number."""

    SOURCE_TRUTH = "source_truth"
    REFERENCE = "reference"
    LIVE = "live"


class Health(StrEnum):
    OK = "ok"
    DAMAGED = "damaged"
    """A file is missing or changed. The version cannot be loaded or served."""
    DELETED = "deleted"
    """Its files were deleted on purpose, see ``Registry.delete_files``. It is never loaded again, and
    its scores, its decisions and where it came from stay."""


@dataclass(frozen=True, slots=True, kw_only=True)
class BaseModel:
    """The model that a version was trained from."""

    model_id: str
    """The ID in ``catalogue``."""
    name: str
    revision: str
    """The exact commit. A branch name such as ``main`` is refused, because it moves."""
    digest: str
    """One SHA-256 over all weight files, made by ``weights_digest``."""
    licence: str = "unknown"


@dataclass(frozen=True, slots=True, kw_only=True)
class DatasetRef:
    dataset_version_id: str
    digest: str
    role: DatasetRole = DatasetRole.TRAINING


@dataclass(frozen=True, slots=True, kw_only=True)
class TeacherRef:
    """A model whose answers or scores went into the training data."""

    model_id: str
    name: str
    terms_version: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class VersionFile:
    """One file of a version. The content is in ``core.artifacts`` under its digest."""

    name: str
    """The file name that other tools expect, such as ``adapter_model.safetensors``."""
    digest: str
    """SHA-256 as 64 hexadecimal characters."""
    size_bytes: int
    role: FileRole


@dataclass(frozen=True, slots=True, kw_only=True)
class Score:
    """One result of one evaluation, as a summary. The cases stay in ``evaluation``."""

    evaluation_id: str
    test_set_version_id: str
    against: ScoreAgainst
    value: float
    """From 0 to 1."""
    low: float
    """Lower end of the confidence interval."""
    high: float
    cases: int
    measured_at: datetime
    slice_name: str | None = None
    """``None`` for the whole test set."""


@dataclass(frozen=True, slots=True, kw_only=True)
class NewVersion:
    """What training, distillation or an import passes to ``register``."""

    line_id: str
    run_id: str
    """The run that made it. It is also the key that stops a second registration."""
    base: BaseModel
    method: Method
    datasets: Sequence[DatasetRef]
    """Empty only when an import does not say what it was trained on."""
    files: Sequence[VersionFile]
    owner_name: str
    origin: VersionOrigin = VersionOrigin.RUN
    teachers: Sequence[TeacherRef] = ()
    parent_version_id: str | None = None
    """The version this one was made from, by a fork or as a student of our own model."""
    settings: Mapping[str, str | int | float | bool | None] = field(default_factory=dict)
    """Rank, learning rate, seed and so on, as in the run file. No paths and no secrets."""
    precision: str | None = None
    """How the base weights were loaded for training, for example ``4bit`` (TRN-17)."""
    trained_at: datetime | None = None
    note: str | None = None
    """Needed for ``FAILED_RUN``: why this checkpoint is worth keeping."""


def trained_version(version: Version, get: Callable[[str], Version]) -> Version:
    """The version that ``version.run_id`` trained. For a build that is its original."""
    while version.origin is VersionOrigin.BUILD and version.parent_version_id is not None:
        version = get(version.parent_version_id)
    return version


def check_build(new: NewVersion, original: Version | None) -> None:
    """Raises InvalidVersionError when a build is not made from this version."""
    if original is None:
        raise InvalidVersionError(
            "The field “parent_version_id” is empty. A build has an original."
        )
    same = (
        ("line_id", new.line_id == original.line_id),
        ("base", new.base == original.base),
        ("method", new.method == original.method),
        ("datasets", tuple(new.datasets) == original.datasets),
        ("teachers", tuple(new.teachers) == original.teachers),
        ("files", tuple(new.files) == original.files),
    )
    for field_name, is_same in same:
        if not is_same:
            raise InvalidVersionError(
                f"The field “{field_name}” is not the one of {original.name}, which this build is "
                "made from."
            )


@dataclass(frozen=True, slots=True, kw_only=True)
class Hold:
    """Somebody, or the app, took a version out of service. Its state and its release stay as
    they are, and it answers no real user until a person lets it."""

    since: datetime
    reason: str
    by: Actor


@dataclass(frozen=True, slots=True, kw_only=True)
class Version:
    """A registered version."""

    id: str
    line_id: str
    project_id: str
    number: int
    """Counted from 1 in each line, and never used twice."""
    run_id: str
    origin: VersionOrigin
    base: BaseModel
    method: Method
    datasets: tuple[DatasetRef, ...]
    teachers: tuple[TeacherRef, ...]
    files: tuple[VersionFile, ...]
    owner_name: str
    status: VersionStatus
    traffic_percent: int
    """The share of the traffic of the line, from 0 to 100."""
    revision: int
    """Goes up with every change. Pass it to ``set_status`` to be sure that nothing
    changed since you read the version."""
    registered_at: datetime
    status_changed_at: datetime
    scores: tuple[Score, ...] = ()
    parent_version_id: str | None = None
    settings: Mapping[str, str | int | float | bool | None] = field(default_factory=dict)
    precision: str | None = None
    trained_at: datetime | None = None
    note: str | None = None
    health: Health = Health.OK
    health_reason: str | None = None
    held: Hold | None = None

    @property
    def name(self) -> str:
        """What a person sees, for example "v3"."""
        return f"v{self.number}"

    @property
    def is_adapter(self) -> bool:
        """True when it needs its base model to run."""
        return any(f.role is FileRole.ADAPTER for f in self.files)

    def as_dict(self) -> dict[str, object]:
        """The data of ``TOPIC_VERSION_REGISTERED``, ``TOPIC_VERSION_DAMAGED`` and
        ``TOPIC_HOLD_CHANGED``."""
        return {
            "version_id": self.id,
            "line_id": self.line_id,
            "project_id": self.project_id,
            "number": self.number,
            "status": self.status.value,
            "health": self.health.value,
            "reason": self.health_reason,
            "is_held": self.held is not None,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class VersionPage:
    items: tuple[Version, ...]
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class StatusChange:
    """One change of one version."""

    version_id: str
    line_id: str
    before: VersionStatus
    after: VersionStatus
    traffic_before: int
    traffic_after: int
    actor: Actor
    reason: str
    at: datetime

    def as_dict(self) -> dict[str, object]:
        """The data of ``TOPIC_STATUS_CHANGED``."""
        return {
            "version_id": self.version_id,
            "line_id": self.line_id,
            "before": self.before.value,
            "after": self.after.value,
            "traffic_before": self.traffic_before,
            "traffic_after": self.traffic_after,
            "actor": self.actor.name,
            "reason": self.reason,
            "at": self.at.isoformat(),
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class ServeCheck:
    """The answer to "may this version answer real users now?"."""

    version_id: str
    allowed: bool
    reasons: tuple[str, ...] = ()
    """Every reason against it, as plain sentences. Empty when it is allowed."""
    next_step: str | None = None


# Checks before loading (REG-8)


class LoadPurpose(StrEnum):
    PRODUCTION = "production"
    """Answers real users. The version also needs a release (EVL-8)."""
    EVALUATION = "evaluation"
    CHAT = "chat"
    """A test by the user, marked as a test on the screen (DSK-9)."""


class SignedBy(StrEnum):
    THIS_WORKSPACE = "this_workspace"
    TRUSTED_KEY = "trusted_key"
    """Signed in another workspace, and the user confirmed its key."""
    NOT_SIGNED_BY_YOU = "not_signed_by_you"
    """Came from outside without a signature we know. The user accepted it, and this
    workspace signed that decision."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LoadPermit:
    """Load exactly these files, and no others."""

    version_id: str
    purpose: LoadPurpose
    base: BaseModel
    files: tuple[VersionFile, ...]
    """Open each one through ``core.artifacts`` by its digest, never by a path that
    came from somewhere else."""
    signed_by: SignedBy
    key_id: str
    checked_at: datetime


# Lineage (REG-3)


class NodeKind(StrEnum):
    FOLDER = "folder"
    DOCUMENT = "document"
    CHUNK = "chunk"
    ROW = "row"
    DATASET_VERSION = "dataset_version"
    TEACHER = "teacher"
    RUN = "run"
    BASE_MODEL = "base_model"
    VERSION = "version"
    EVALUATION = "evaluation"
    TEST_SET_VERSION = "test_set_version"
    DECISION = "decision"


class Direction(StrEnum):
    BACKWARD = "backward"
    """From a version to what it is made of."""
    FORWARD = "forward"
    """From a document to everything it touched."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TraceNode:
    kind: NodeKind
    id: str
    """The ID in the module that owns the object."""
    label: str
    """A name for people. It was stored with the link, so it is there even after the
    object was deleted."""
    digest: str | None = None
    object_version: str | None = None
    """The version of a document, or the revision of a base model."""
    deleted: bool = False
    """The object is gone at its source. The link and the label stay."""
    screen_path: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class TraceEdge:
    """``source`` went into ``target``. The edge has the same direction in both traces.

    A folder, a document, a passage and a row each have one edge to every dataset version
    that they went into, so that a page never has more edges than a person can follow."""

    source_kind: NodeKind
    source_id: str
    target_kind: NodeKind
    target_id: str
    rows: int | None = None
    """How many rows of the target were made from the source."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TraceGroup:
    """How many nodes of one kind the whole trace has, also those on other pages."""

    kind: NodeKind
    count: int


@dataclass(frozen=True, slots=True, kw_only=True)
class TraceGap:
    """A place where the trace ends although something should come next."""

    kind: NodeKind
    id: str
    reason: str
    is_error: bool
    """False when it is known and fine, for example a dataset imported without sources.
    True when a link is missing and should not be."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LinkReport:
    """What the daily check of all links found."""

    checked_at: datetime
    versions: int
    datasets: int
    documents: int
    gaps: tuple[TraceGap, ...] = ()

    @property
    def errors(self) -> tuple[TraceGap, ...]:
        return tuple(gap for gap in self.gaps if gap.is_error)


@dataclass(frozen=True, slots=True, kw_only=True)
class Trace:
    root: TraceNode
    direction: Direction
    groups: tuple[TraceGroup, ...]
    """Totals over the whole trace, so that a screen can show groups first."""
    nodes: tuple[TraceNode, ...]
    """One page, nearest to the root first. The root itself is not in it."""
    edges: tuple[TraceEdge, ...]
    """The edges between the root, the nodes on this page and the nodes before it."""
    gaps: tuple[TraceGap, ...] = ()
    next_cursor: str | None = None

    @property
    def is_complete(self) -> bool:
        """False when a link is missing because of an error."""
        return not any(gap.is_error for gap in self.gaps)


# Deliberate decisions (REG-4, REG-7)


class GateKind(StrEnum):
    """The important steps. Each one waits for a decision of a person, with a reason."""

    SOURCE = "source"
    """A new source of documents joins a project."""
    TEACHER = "teacher"
    """A model may write or score training data."""
    DATASET = "dataset"
    """A dataset version may be used for training."""
    PROMOTION = "promotion"
    """A model version may answer real users."""
    ROUTING = "routing"
    """The rules that send requests to models change."""
    REFRESH = "refresh"
    """The app starts to rebuild a model by itself, because documents changed or a test failed."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GateSubject:
    """What the decision is about."""

    type: str
    """For example ``source``, ``model``, ``dataset_version``, ``version`` or ``policy``."""
    id: str
    name: str
    """What a person sees, for example "Claims questions, version 3"."""
    version: str
    """Exactly which content: a digest, a commit or a version number. A decision holds only
    for this one, so put everything into it that makes the step a different step."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GateChange:
    """One line of "what will change"."""

    what: str
    before: str | None = None
    after: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class GateEvidence:
    """One line of what speaks for or against the step."""

    label: str
    value: str
    is_ok: bool | None = None
    """None when it is only information."""
    ref: str | None = None
    """The ID or digest of the object behind it, so that it can be found again."""
    screen_path: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class GateProblem:
    """A reason why the step must not happen in the normal way. Only an override allows it."""

    id: str
    """Always the same for the same problem, for example ``evaluation.critical_cases``. An
    override covers the problems that the person saw. A new one needs a new decision."""
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class GateRequest:
    """What a person has to see before they decide. Put no text from documents in it."""

    kind: GateKind
    project_id: str
    title: str
    """The step in words, for example "Use “Claims questions”, version 3, for training"."""
    subjects: tuple[GateSubject, ...]
    line_id: str | None = None
    changes: tuple[GateChange, ...] = ()
    evidence: tuple[GateEvidence, ...] = ()
    problems: tuple[GateProblem, ...] = ()
    screen_path: str | None = None
    """Where the person goes on after the decision."""

    @property
    def digest(self) -> str:
        """Changes when anything on the page of the gate changes."""
        return hashlib.sha256(
            json.dumps(asdict(self), sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()


@dataclass(frozen=True, slots=True, kw_only=True)
class GateOverride:
    """Allows a step in spite of its problems, for a limited time."""

    approver_name: str
    """The person who answers for it."""
    ends_at: datetime
    """At most ``MAX_OVERRIDE`` from now. After this the override has no effect any more."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GateMaker:
    """Somebody who built, trained, changed or wrote what the gate is about (REG-5)."""

    actor: Actor
    did: tuple[str, ...]
    """In words that go on from "They ", for example "trained it" or "changed its dataset"."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GateApproval:
    """One yes. When a gate needs two people, it stays open after the first one."""

    by: Actor
    at: datetime
    reason: str
    named_by: str = ""
    """Who let this person stand in while an approver was away. Empty for an approver."""
    is_outdated: bool = False
    """The page changed after this approval, so it does not count any more."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GateDecision:
    """One decision, with an exact copy of what the person saw. Only its end is added later."""

    id: str
    gate_id: str
    request: GateRequest
    is_approved: bool
    reason: str
    requested_by: Actor
    decided_by: Actor
    decided_at: datetime
    override: GateOverride | None = None
    is_automatic: bool = False
    """Nobody was asked. The gate was off for this project, and ``reason`` says why, or a rule
    that a person had set let it happen (``by_rule``)."""
    ended_at: datetime | None = None
    """Set when the decision has no effect any more, before its time or without one."""
    end_reason: str | None = None
    made_by: tuple[GateMaker, ...] = ()
    """Who built what this is about, as the activity log said it at the decision."""
    approvals: tuple[GateApproval, ...] = ()
    """Everybody who said yes, the last one is ``decided_by``. Empty for a refusal, and for
    decisions from before the app kept them."""

    @property
    def same_person(self) -> bool:
        """Somebody who asked for the step or built it also approved it. In the desktop app this
        is the normal case, and every page and evidence pack says so. On the team server it
        cannot happen."""
        involved = [self.requested_by, *(it.actor for it in self.made_by)]
        return not self.is_automatic and self.decided_by in involved

    @property
    def by_rule(self) -> bool:
        """``decided_by`` had allowed this beforehand, for whatever passes its tests. Nobody
        looked at this one."""
        return self.is_automatic and self.decided_by.kind is ActorKind.USER

    def is_valid(self, now: datetime) -> bool:
        return (
            self.is_approved
            and self.ended_at is None
            and (self.override is None or now < self.override.ends_at)
        )


class GateState(StrEnum):
    OPEN = "open"
    APPROVED = "approved"
    REFUSED = "refused"
    WITHDRAWN = "withdrawn"
    """The step is no longer wanted, or its object is gone."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Gate:
    """One question to a person. It stays open until somebody answers, also when the app
    is closed in between."""

    id: str
    state: GateState
    request: GateRequest
    opened_by: Actor
    opened_at: datetime
    changed_at: datetime
    """When the request last changed. Later than ``opened_at`` means: look again."""
    decision: GateDecision | None = None
    approvals: tuple[GateApproval, ...] = ()
    """Everybody who said yes to an open gate until now, the oldest first."""
    approvals_needed: int = 1

    def as_dict(self) -> dict[str, object]:
        """The data of ``TOPIC_GATE_OPENED``, ``_CHANGED`` and ``_DECIDED``."""
        return {
            "gate_id": self.id,
            "kind": self.request.kind.value,
            "project_id": self.request.project_id,
            "line_id": self.request.line_id,
            "state": self.state.value,
            "decision_id": None if self.decision is None else self.decision.id,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class GatePage:
    items: tuple[Gate, ...]
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class GateCheck:
    """The answer to "may this step happen now?", without asking anybody."""

    is_allowed: bool
    reason: str
    decision: GateDecision | None = None
    """The newest one for the same subject, also when it does not allow the step."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GateSetting:
    kind: GateKind
    is_on: bool
    approvals_needed: int = 1
    """How many people have to say yes, 1 or 2."""
    reason: str | None = None
    """Why it was turned off or on again. None when nobody changed it."""
    changed_by: Actor | None = None
    changed_at: datetime | None = None


# Taking a version out, and bringing one in (REG-9)

EXPORT_FORMAT = "nx.export/v1"


class FileKind(StrEnum):
    ADAPTER = "adapter"
    MODEL = "model"
    BASE = "base"
    DATASET = "dataset"
    TESTS = "tests"
    EVALUATION = "evaluation"
    SETTINGS = "settings"
    GUIDE = "guide"


class ListedFile(ContractModel):
    path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(ge=0)
    kind: FileKind


class ListedBase(ContractModel):
    model_id: str
    name: str
    revision: str
    digest: str
    """One SHA-256 over all its safetensors files."""
    licence: str
    repository: str | None
    """On Hugging Face. ``null`` for a model that came from a folder."""


class ListedTeacher(ContractModel):
    model_id: str
    name: str
    terms_version: str | None


class ListedVersion(ContractModel):
    id: str
    line_name: str
    number: int
    run_id: str
    origin: VersionOrigin
    method: Method
    base: ListedBase
    owner_name: str
    teachers: list[ListedTeacher]
    settings: dict[str, str | int | float | bool | None]
    precision: str | None
    trained_at: datetime | None
    note: str | None
    files: dict[str, str]
    """The name of each file of the version, and where it is in the export."""


class ListedSignature(ContractModel):
    """Ed25519 over the text of ``statement``. docs/decisions/E17.5.md says what it covers."""

    statement: str
    signature: str
    public_key: str


class ListedDataset(ContractModel):
    version_id: str
    name: str
    number: int
    role: DatasetRole
    digest: str
    row_count: int
    folder: str | None
    """``null`` when the rows are not in the export."""
    rows_left_out: int = 0
    """Rows that are blind test cases now."""


class ListedTests(ContractModel):
    test_set_id: str
    name: str
    version: int
    path: str | None
    open_cases: int
    blind_cases: int
    has_blind_cases: bool
    """The blind cases are in the file, so they do not count as blind any more."""


class ListedLicence(ContractModel):
    applies_to: str
    name: str
    version: str
    url: str
    read_on: date
    """The day on which the terms were read for the catalogue."""
    summary: str
    conditions: list[str]


class NotInExport(ContractModel):
    what: str
    reason: str


class ExportList(ContractModel):
    """``export.json``, the last file of an export. The format is open, and
    docs/decisions/E17.6.md describes it. A reader ignores a field that it does not know. A change
    that an older reader would misunderstand gets a new ``EXPORT_FORMAT``."""

    format: str
    made_at: datetime
    made_with: str
    sample_data: bool
    """True when something in it is made up."""
    version: ListedVersion
    signature: ListedSignature | None
    datasets: list[ListedDataset]
    tests: list[ListedTests]
    licences: list[ListedLicence]
    left_out: list[NotInExport]
    files: list[ListedFile]


@dataclass(frozen=True, slots=True, kw_only=True)
class ExportWanted:
    """The adapter, the results and the settings are always in an export."""

    base: bool = False
    datasets: bool = True
    tests: bool = True
    blind_reason: str | None = None
    """Set only after the user was warned. The blind cases are then used up for good."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ExportPart:
    """What the user can choose, and why something cannot be in the export."""

    name: str
    size_bytes: int | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ExportChoice:
    """What an export of a version can hold."""

    model: tuple[ExportPart, ...]
    base: ExportPart
    datasets: tuple[ExportPart, ...]
    tests: tuple[TestSet, ...]
    licences: tuple[ListedLicence, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class Export:
    id: str
    version_id: str
    file_name: str
    size_bytes: int
    """Of all files together. The ZIP file is not larger, apart from its list of names."""
    content: ExportList
    made_at: datetime


class KeyState(StrEnum):
    """What this workspace knows about a key that signs versions (REG-8)."""

    ACTIVE = "active"
    """The key that this workspace signs with."""
    OLD = "old"
    """An earlier key of this workspace. Its signatures stay valid."""
    UNKNOWN = "unknown"
    """Came with an import. Nobody has confirmed it yet."""
    TRUSTED = "trusted"
    """The key of another workspace, confirmed by the user."""
    REFUSED = "refused"
    """The user does not trust it, or not any more. Nothing signed with it is loaded."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ReceivedExport:
    """What is in an export that came from another workspace."""

    content: ExportList
    size_bytes: int
    key_fingerprint: str | None
    key_state: KeyState | None
    """``None`` when the version was not signed."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ReceivedDataset:
    name: str
    version_id: str | None
    """The dataset version in this workspace. ``None`` when there is none."""
    has_same_digest: bool
    problem: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ReceivedTests:
    name: str
    test_set_id: str | None
    """The test set in this workspace. ``None`` when it was not made."""
    problem: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Imported:
    version: Version
    """A candidate. It has no scores, because results of another workspace are not our own."""
    datasets: tuple[ReceivedDataset, ...]
    tests: tuple[ReceivedTests, ...]


# Errors


class RegistryError(Exception):
    """Every error has a stable code, a plain sentence and a next step."""

    code = "registry.error"
    status = 400
    next_step = "Try again. If it happens again, open the version and read its history."

    def __init__(self, detail: str, *, next_step: str | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        if next_step is not None:
            self.next_step = next_step


class VersionNotFoundError(RegistryError):
    code = "registry.version_not_found"
    status = 404
    next_step = "Go back to the list of versions and choose one that is there."


class InvalidVersionError(RegistryError):
    """The data passed to ``register`` cannot be used."""

    code = "registry.invalid_version"
    status = 422
    next_step = "Correct the named field and register the version again."


class RunAlreadyRegisteredError(RegistryError):
    """The run is registered with other files, base or data. This is never a repeat."""

    code = "registry.run_already_registered"
    status = 409
    next_step = "Open the version that is there. A different result needs a run of its own."


class StatusChangeRefusedError(RegistryError):
    """The change is not allowed from the present state."""

    code = "registry.status_change_refused"
    status = 409


class StatusConflictError(RegistryError):
    """Somebody else changed the version or its line first."""

    code = "registry.status_conflict"
    status = 409
    next_step = "Load the version again, look at its new state, and decide again."


class NotReleasedError(RegistryError):
    """The version has no valid release, so it may not answer real users (EVL-8)."""

    code = "registry.not_released"
    status = 409
    next_step = "Open the version, pass the promotion gate, and release it."


class AudienceNotAllowedError(NotReleasedError):
    """Somebody who can ask the model may not see what it learned from (DAT-12)."""

    code = "registry.audience_not_allowed"
    next_step = "Open the dataset, and look at its audience."


class VersionHeldError(NotReleasedError):
    code = "registry.version_held"
    next_step = "Open the version, look at the reason, and let it answer again."


class VersionDamagedError(RegistryError):
    code = "registry.version_damaged"
    status = 409
    next_step = "Restore the file from a backup or import it again, then check the version."


class FilesDeletedError(VersionDamagedError):
    code = "registry.files_deleted"
    next_step = "Use another version, or train a new one with the same settings."


class VersionInUseError(RegistryError):
    """The version answers real users, or the app would go back to it."""

    code = "registry.version_in_use"
    status = 409
    next_step = "Let another version take over first, or retire this one."


class LoadRefusedError(RegistryError):
    """``check_load`` said no. The files must not be loaded."""

    code = "registry.load_refused"
    status = 409


class FileChangedError(LoadRefusedError):
    """A file is missing, or its content is not what was signed."""

    code = "registry.file_changed"
    next_step = "Restore the file from a backup or import it again. Do not load this version."


class BaseModelMismatchError(LoadRefusedError):
    code = "registry.base_model_mismatch"
    next_step = "Load the base model that the version was trained on."


class SignatureInvalidError(LoadRefusedError):
    code = "registry.signature_invalid"
    next_step = "Do not load this version. Import it again from a place you trust."


class SignatureMissingError(LoadRefusedError):
    """Made before signing existed, or imported and not confirmed yet."""

    code = "registry.signature_missing"
    next_step = "Open the version, check where it came from, and sign it."


class KeyNotTrustedError(LoadRefusedError):
    code = "registry.key_not_trusted"
    next_step = "Compare the key with its owner, then confirm it in Registry, Keys."


class SecretStoreLockedError(LoadRefusedError):
    """The check cannot run. It is never skipped."""

    code = "registry.secret_store_locked"
    status = 423
    next_step = "Unlock the secret store of your computer, then try again."


class InvalidCursorError(RegistryError):
    code = "registry.invalid_cursor"
    next_step = "Load the list again from the start."


class TraceNotFoundError(RegistryError):
    code = "registry.trace_not_found"
    status = 404
    next_step = "Open the trace from a version, a dataset or a document."


class GateOpenError(RegistryError):
    """The step waits for a decision. Do not do it. The person decides on the page of the
    gate, and then the step is asked for again."""

    code = "registry.gate_open"
    status = 409

    def __init__(self, gate: Gate) -> None:
        super().__init__(
            f"This step needs a decision first: {gate.request.title}.",
            next_step="Open “Decisions”, look at the evidence and decide. Then do this step again.",
        )
        self.gate_id = gate.id
        self.screen_path = f"/registry/gates/{gate.id}"


class GateNotFoundError(RegistryError):
    code = "registry.gate_not_found"
    status = 404
    next_step = "Open “Decisions” and choose one from the list."


class GateClosedError(RegistryError):
    """Somebody decided already, or the question was withdrawn."""

    code = "registry.gate_closed"
    status = 409
    next_step = "Load the page again and read the decision."


class GateChangedError(RegistryError):
    """The evidence is not what the person saw."""

    code = "registry.gate_changed"
    status = 409
    next_step = "Look at the changed page, then decide again."


class GateRefusedError(RegistryError):
    """This decision is not possible, for example because a reason or an end date is missing."""

    code = "registry.gate_refused"
    status = 422


class ExportNotFoundError(RegistryError):
    code = "registry.export_not_found"
    status = 404
    next_step = "Open the version and make the export again."


class NotAnExportError(RegistryError):
    code = "registry.not_an_export"
    status = 422
    next_step = "Ask for the file again, and compare its size with the original."


class NewerExportError(NotAnExportError):
    code = "registry.export_too_new"
    next_step = "Update the app, then import the file again."


# The interface


@runtime_checkable
class Registry(Protocol):
    def register(self, new: NewVersion) -> Version:
        """Add one candidate for one run.

        The same run with the same content returns the version that is already there.
        Raises InvalidVersionError, RunAlreadyRegisteredError, and the errors of
        ``projects.require_writable``.
        """
        ...

    def get(self, version_id: str) -> Version:
        """Raises VersionNotFoundError. Retired and damaged versions are returned too."""
        ...

    def find_by_run(self, run_id: str) -> Version | None: ...

    def list_versions(
        self,
        line_id: str,
        *,
        statuses: Sequence[VersionStatus] = (),
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> VersionPage:
        """The versions of one line, newest first. No ``statuses`` means all."""
        ...

    def live(self, line_id: str) -> Version | None:
        """The version that is live now, or None."""
        ...

    def rollback_target(self, line_id: str) -> Version | None:
        """The version to go back to: the one that was live last, and is neither damaged nor
        held back."""
        ...

    def add_scores(self, version_id: str, scores: Sequence[Score]) -> Version:
        """Called by ``evaluation`` when a run ends. The same evaluation, test set, slice
        and comparison replaces its earlier score."""
        ...

    def set_status(
        self,
        version_id: str,
        status: VersionStatus,
        *,
        reason: str,
        actor: Actor | None = None,
        traffic_percent: int | None = None,
        replaces: str | None = None,
        expected_revision: int | None = None,
    ) -> StatusChange:
        """Change the state of a version. All of it happens, or none of it. Left out,
        ``actor`` is the local user.

        ``traffic_percent`` is needed for ``CANARY``, from 1 to 99. Call it again with
        ``CANARY`` and another number for the next step of a rollout.

        ``replaces`` is needed for ``LIVE`` when another version is live: name that
        version. In the same step it becomes the rollback target. When the new live
        version was itself a rollback target, this is a step back, and the replaced
        version becomes a candidate again, so that nobody returns to it by accident.

        A version that becomes a candidate again, or is retired, loses its release. It needs
        a new decision before it can answer real users again.

        ``expected_revision`` is the ``revision`` you saw. With it, a change by somebody
        else in between raises StatusConflictError.

        Raises StatusChangeRefusedError, StatusConflictError, NotReleasedError (for
        ``SHADOW``, ``CANARY`` and ``LIVE``), VersionDamagedError, VersionNotFoundError.
        """
        ...

    def hold_back(self, version_id: str, *, reason: str, actor: Actor | None = None) -> Version:
        """Take a version out of service at once. ``can_serve`` says no from now on, so the
        router sends the requests to the next model of its policy. Its state stays. A version
        that is held back already stays as it is, with its first reason."""
        ...

    def let_answer(self, version_id: str, *, reason: str, actor: Actor | None = None) -> Version:
        """End ``hold_back``. Only call this for a person who has looked at the reason. The
        version still needs its release."""
        ...

    def ask_release(self, version_id: str) -> Gate:
        """Ask a person whether a version may answer real users. The same question is stored
        once. Raises GateRefusedError for a version that is released or retired, and
        VersionDamagedError."""
        ...

    def release_by_rule(self, version_id: str, *, allowed_by: Actor, reason: str) -> GateDecision:
        """Let a version answer real users without a question, because ``allowed_by`` has turned
        that on for refreshes of this model line (MON-5). It moves no traffic.

        Raises GateRefusedError when the tests of the version do not allow a release, or when the
        project wants two people to look. On the team server it also raises for somebody who may
        not approve this one, such as the person who changed its dataset. Then ask a person with
        ``ask_release``."""
        ...

    def can_serve(self, version_id: str) -> ServeCheck:
        """Whether the version may answer real users now: it is released, the release has
        not ended, it is not held back, and it is not damaged. For a version that never answered real
        users it asks ``check_audience`` too. Fast enough to ask for each policy change, but
        it does not read the files. Raises VersionNotFoundError."""
        ...

    def check_audience(self, version_id: str) -> ServeCheck:
        """Whether everybody who can ask the model may see all that it learned from (DAT-12).
        ``datasets`` works it out, and a person can allow it there with a reason.

        For a version that answers real users already, tell a person and never stop it. The
        sentences name no document, so they can be kept. Raises VersionNotFoundError."""
        ...

    def check_files(self, version_id: str) -> Version:
        """Read every file and compare its digest. Sets or clears ``DAMAGED``."""
        ...

    def delete_files(
        self,
        version_id: str,
        *,
        reason: str,
        actor: Actor | None = None,
        although_in_use: bool = False,
    ) -> Version:
        """Delete the files of a version for good: its weights and their settings. The version stays,
        with ``Health.DELETED``, so that its evidence can still be read. A second call goes on
        where the first one stopped.

        A file that something else needs too, such as another version, stays in the store.

        Raises VersionInUseError for a version that is live, a canary, in shadow, or the one to go
        back to. With ``although_in_use`` a person has decided it all the same: the version is
        held back first, so that the router sends the requests to the next model of its policy.
        Raises ``security.UnderHoldError`` while a legal hold protects the version."""
        ...

    def check_load(
        self,
        version_id: str,
        purpose: LoadPurpose,
        *,
        base_digest: str | None = None,
    ) -> LoadPermit:
        """Call this before every load, on every path, and load only what it returns.

        Checks the files, the signature and the base model. For ``PRODUCTION`` it checks
        the release too. ``base_digest`` is the ``weights_digest`` of the base model that
        you are about to put under an adapter, and is needed for an adapter. Raises
        LoadRefusedError, NotReleasedError, VersionDamagedError or VersionNotFoundError.
        """
        ...

    def trace(
        self,
        id: str,
        direction: Direction,
        *,
        kind: NodeKind | None = None,
        only: Sequence[NodeKind] = (),
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> Trace:
        """Follow the links from one object, in one direction.

        ``kind`` says what ``id`` is. Without it the registry looks it up. ``only`` keeps
        just these kinds in ``nodes``. ``groups`` always counts everything. Raises
        TraceNotFoundError.
        """
        ...

    def check_links(self) -> LinkReport:
        """Follows every link of every version, and compares both directions. Monitoring
        calls it once a day. It never raises for a broken link: the report names it."""
        ...


class GateOwner(Protocol):
    """The module that owns a step. It keeps an open gate up to date."""

    def refresh(self, request: GateRequest) -> GateRequest | None:
        """The same question with the evidence of this moment. Called each time a person
        looks at the gate or decides. None when the step is no longer possible."""
        ...

    def decided(self, decision: GateDecision) -> None:
        """Called once after a decision was stored. Do the step here if you like, or do
        nothing: the person can start it again, and ``require`` then lets it through."""
        ...


@runtime_checkable
class Gates(Protocol):
    """Deliberate decisions. A module that is about to do an important step asks::

        registry.get(Gates).require(GateRequest(kind=GateKind.DATASET, ...))

    The call returns when a valid decision is there, and raises GateOpenError otherwise. Ask
    before you open a ``db.session()`` of your own, because the call stores the question.
    """

    def require(self, request: GateRequest, *, actor: Actor | None = None) -> GateDecision:
        """Let the step happen, or ask for a decision.

        A decision lets it happen when it is approved, has not ended, is about the same
        subjects in the same versions, and covers every problem in the request. When the gate
        is off for the project and the request has no problems, the call notes that nobody
        was asked and returns. In all other cases it stores the question once and raises
        GateOpenError. Left out, ``actor`` is whoever is acting now.
        """
        ...

    def check_gate(self, request: GateRequest) -> GateCheck:
        """The answer that ``require`` would give. It changes nothing."""
        ...

    def open_gate(self, request: GateRequest, *, actor: Actor | None = None) -> Gate:
        """Ask for a decision before the step is started. The same question is stored once,
        and a repeat brings its evidence up to date."""
        ...

    def get_gate(self, gate_id: str) -> Gate:
        """An open gate comes with the evidence of this moment. Raises GateNotFoundError."""
        ...

    def list_gates(
        self,
        *,
        project_id: str | None = None,
        kinds: Sequence[GateKind] = (),
        states: Sequence[GateState] = (),
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> GatePage:
        """Newest first."""
        ...

    def decide(
        self,
        gate_id: str,
        *,
        seen: str,
        approve: bool,
        reason: str,
        override: GateOverride | None = None,
        actor: Actor | None = None,
    ) -> GateDecision | None:
        """Answer one gate. ``seen`` is the ``GateRequest.digest`` of what the person saw.

        None means that the approval is stored, and that a second person has to approve too. One
        refusal is enough to close the gate. On the team server nobody can approve what they
        built, trained, changed or asked for themselves.

        A request with problems needs an ``override``. Raises GateChangedError when the
        evidence is another one now, GateRefusedError, GateClosedError, GateNotFoundError, and
        ``security.OwnWorkError``.
        """
        ...

    def withdraw_gate(self, gate_id: str, *, reason: str, actor: Actor | None = None) -> Gate:
        """Close a question that needs no answer any more."""
        ...

    def end_decision(
        self, decision_id: str, *, reason: str, actor: Actor | None = None
    ) -> GateDecision:
        """The decision has no effect from now on. Its record stays."""
        ...

    def decisions_about(
        self, subject_id: str, *, kind: GateKind | None = None
    ) -> tuple[GateDecision, ...]:
        """Every decision about one object, newest first, refusals and ended ones too."""
        ...

    def gate_settings(self, project_id: str) -> tuple[GateSetting, ...]:
        """One for each kind. All gates are on until somebody turns one off."""
        ...

    def set_gate(
        self,
        project_id: str,
        kind: GateKind,
        *,
        is_on: bool,
        reason: str,
        approvals_needed: int | None = None,
        actor: Actor | None = None,
    ) -> GateSetting:
        """Turn a gate on or off for a project, or ask for one or two people. Needs a reason, and
        is logged. On the team server the gates for a release and for the routing stay on, because
        nobody may approve their own work there."""
        ...

    def provide_owner(self, kind: GateKind, owner: GateOwner) -> None:
        """Call this in your module's ``start()``. A second call replaces the first."""
        ...


@runtime_checkable
class Exports(Protocol):
    """Takes a version out of a workspace as one ZIP file, and brings it into another one."""

    def choice(self, version_id: str) -> ExportChoice:
        """What an export of this version can hold, and why something cannot be in it."""
        ...

    def prepare(self, version_id: str, wanted: ExportWanted) -> Export:
        """Put an export together and store it, so that its size and all digests are known before
        a byte goes out. With a ``blind_reason`` the blind cases of its tests are used up."""
        ...

    def get(self, export_id: str) -> Export:
        """Raises ExportNotFoundError, also for one that nobody fetched for 7 days."""
        ...

    def stream(self, export_id: str) -> Iterator[bytes]:
        """The ZIP file, in parts. It is the same byte for byte each time, so that a transfer that
        broke off can go on in the middle. The parts can be cut in another way.

        It breaks off when a file changed since ``prepare``. The file then has no list, so nobody
        can take it for complete."""
        ...

    def look(self, file: Path) -> ReceivedExport:
        """What is in a file that arrived, after every check that ``take_in`` does. It changes
        nothing, and leaves the file where it is. Raises NotAnExportError, and
        InvalidVersionError or LoadRefusedError for a version that would be refused."""
        ...

    def take_in(
        self,
        file: Path,
        *,
        line_id: str,
        note: str,
        with_datasets: bool = True,
        with_tests: bool = True,
    ) -> Imported:
        """Register the version as a candidate of this model line, and make its datasets and test
        sets. ``note`` says where the file came from. The same export twice gives one version. The
        file stays where it is. Whoever acts now is written down as the one who brought it in."""
        ...


# Helpers that the module, the fake and the callers share


def explain_refusal(current: VersionStatus, wanted: VersionStatus) -> tuple[str, str] | None:
    """Why a change is not allowed, and what to do. ``None`` when it is allowed.

    This looks only at the two states. ``set_status`` checks more than that.
    """
    if wanted in ALLOWED_CHANGES[current]:
        return None
    if wanted is current:
        return (
            f"This version is already in the state “{_word(current)}”.",
            "Nothing needs to change.",
        )
    if wanted is VersionStatus.RETIRED and current in TAKES_TRAFFIC:
        return (
            f"This version is in the state “{_word(current)}” and still takes traffic, so it "
            "cannot be retired.",
            "Move its traffic to another version first, then retire it.",
        )
    if current is VersionStatus.RETIRED:
        return (
            f"A retired version cannot change to “{_word(wanted)}” directly.",
            "Make it a candidate again, and let it pass the promotion gate.",
        )
    if wanted is VersionStatus.ROLLBACK_TARGET:
        return (
            "Only a version that is live now can become the rollback target.",
            "Release a newer version. The present one then becomes the rollback target.",
        )
    if current is VersionStatus.ROLLBACK_TARGET:
        return (
            f"The rollback target cannot change to “{_word(wanted)}”.",
            "Make it live again, or retire it.",
        )
    if current is VersionStatus.LIVE:
        return (
            f"A live version cannot change to “{_word(wanted)}”.",
            "Release another version in its place, or go back to the rollback target.",
        )
    return (
        f"A version cannot change from “{_word(current)}” to “{_word(wanted)}”.",
        "Make it a candidate again first.",
    )


def why_unusable(name: str, health: Health, reason: str | None) -> VersionDamagedError | None:
    """What is wrong with the files of a version. None when nothing is."""
    match health:
        case Health.OK:
            return None
        case Health.DAMAGED:
            return VersionDamagedError(f"{name} is damaged: {reason}")
        case Health.DELETED:
            return FilesDeletedError(f"The files of {name} were deleted: {reason}")


def explain_hold(version_name: str, hold: Hold) -> str:
    return f"{version_name} is held back since {hold.since:%Y-%m-%d %H:%M} UTC. {hold.reason}"


def _word(status: VersionStatus) -> str:
    return status.value.replace("_", " ")


def why_not(request: GateRequest, decision: GateDecision | None, now: datetime) -> str | None:
    """Why this decision does not let the step happen. ``None`` when it does."""
    if decision is None:
        return "Nobody has decided about this yet."
    if not decision.is_approved:
        return f"This was refused: {decision.reason}"
    if decision.ended_at is not None:
        return f"The decision has ended: {decision.end_reason}"
    if decision.override is not None and now >= decision.override.ends_at:
        return f"The override ended on {decision.override.ends_at:%Y-%m-%d}."
    # The name of an object may change. Its content may not.
    decided, asked = (
        {(it.type, it.id, it.version) for it in one.subjects} for one in (decision.request, request)
    )
    if decided != asked:
        return "The decision was about another version."
    accepted = {problem.id for problem in decision.request.problems}
    new = [problem.reason for problem in request.problems if problem.id not in accepted]
    if new:
        return "There is a problem that nobody accepted: " + " ".join(new)
    return None


def check_approvals_needed(wanted: int) -> None:
    if wanted not in (1, 2):
        raise GateRefusedError(
            "One or two people can be asked to approve.", next_step="Choose 1 or 2."
        )


def join_approvals(approvals: Sequence[GateOverride]) -> GateOverride | None:
    """Two people who allow a step in spite of its problems both answer for it, until the
    earlier of their two dates."""
    if not approvals:
        return None
    names = dict.fromkeys(one.approver_name.strip() for one in approvals)
    return GateOverride(approver_name=", ".join(names), ends_at=min(it.ends_at for it in approvals))


def check_answer(
    request: GateRequest,
    *,
    approve: bool,
    reason: str,
    override: GateOverride | None,
    now: datetime,
) -> None:
    """The rules for every answer. Raises GateRefusedError."""
    if not reason.strip():
        raise GateRefusedError(
            "A decision needs a reason.", next_step="Write one sentence that says why."
        )
    if override is None:
        if approve and request.problems:
            raise GateRefusedError(
                "This cannot be approved in the normal way: "
                + " ".join(problem.reason for problem in request.problems),
                next_step="Solve the problems first. Or allow it for a limited time, with the "
                "name of the person who answers for it.",
            )
        return
    if not approve or not request.problems:
        raise GateRefusedError(
            "An override is only for a step with problems.",
            next_step="Decide without an override.",
        )
    if not override.approver_name.strip():
        raise GateRefusedError(
            "An override needs the name of the person who answers for it.",
            next_step="Write the name.",
        )
    if not now < override.ends_at <= now + MAX_OVERRIDE:
        raise GateRefusedError(
            f"The end of an override must be in the next {MAX_OVERRIDE.days} days.",
            next_step="Choose an earlier or later date.",
        )


def weights_digest(files: Mapping[str, str]) -> str:
    """One digest for a model that has several weight files.

    ``files`` maps each safetensors file name to its SHA-256. The order does not matter.
    Use this for ``BaseModel.digest`` and for ``check_load(base_digest=...)``, so that
    training and serving mean the same number.
    """
    if not files:
        raise ValueError("a model has at least one weight file")
    lines = [f"{digest.lower()}  {name}\n" for name, digest in sorted(files.items())]
    return hashlib.sha256("".join(lines).encode()).hexdigest()


__all__ = [
    "ALLOWED_CHANGES",
    "DEFAULT_LIMIT",
    "EXPORT_FORMAT",
    "MAX_LIMIT",
    "MAX_OVERRIDE",
    "TAKES_TRAFFIC",
    "TOPIC_FILES_DELETED",
    "TOPIC_GATE_CHANGED",
    "TOPIC_GATE_DECIDED",
    "TOPIC_GATE_OPENED",
    "TOPIC_HOLD_CHANGED",
    "TOPIC_STATUS_CHANGED",
    "TOPIC_VERSION_DAMAGED",
    "TOPIC_VERSION_REGISTERED",
    "Actor",
    "AudienceNotAllowedError",
    "BaseModel",
    "BaseModelMismatchError",
    "DatasetRef",
    "DatasetRole",
    "Direction",
    "Export",
    "ExportChoice",
    "ExportList",
    "ExportNotFoundError",
    "ExportPart",
    "ExportWanted",
    "Exports",
    "FileChangedError",
    "FileKind",
    "FileRole",
    "Gate",
    "GateApproval",
    "GateChange",
    "GateChangedError",
    "GateCheck",
    "GateClosedError",
    "GateDecision",
    "GateEvidence",
    "GateKind",
    "GateMaker",
    "GateNotFoundError",
    "GateOpenError",
    "GateOverride",
    "GateOwner",
    "GatePage",
    "GateProblem",
    "GateRefusedError",
    "GateRequest",
    "GateSetting",
    "GateState",
    "GateSubject",
    "Gates",
    "Health",
    "Hold",
    "Imported",
    "InvalidCursorError",
    "InvalidVersionError",
    "KeyNotTrustedError",
    "KeyState",
    "LinkReport",
    "ListedBase",
    "ListedDataset",
    "ListedFile",
    "ListedLicence",
    "ListedSignature",
    "ListedTeacher",
    "ListedTests",
    "ListedVersion",
    "LoadPermit",
    "LoadPurpose",
    "LoadRefusedError",
    "Method",
    "NewVersion",
    "NewerExportError",
    "NodeKind",
    "NotAnExportError",
    "NotInExport",
    "NotReleasedError",
    "ReceivedDataset",
    "ReceivedExport",
    "ReceivedTests",
    "Registry",
    "RegistryError",
    "RunAlreadyRegisteredError",
    "Score",
    "ScoreAgainst",
    "SecretStoreLockedError",
    "ServeCheck",
    "SignatureInvalidError",
    "SignatureMissingError",
    "SignedBy",
    "StatusChange",
    "StatusChangeRefusedError",
    "StatusConflictError",
    "TeacherRef",
    "Trace",
    "TraceEdge",
    "TraceGap",
    "TraceGroup",
    "TraceNode",
    "TraceNotFoundError",
    "Version",
    "VersionDamagedError",
    "VersionFile",
    "VersionHeldError",
    "VersionNotFoundError",
    "VersionOrigin",
    "VersionPage",
    "VersionStatus",
    "check_answer",
    "check_approvals_needed",
    "check_build",
    "explain_hold",
    "explain_refusal",
    "join_approvals",
    "trained_version",
    "weights_digest",
    "why_not",
]
