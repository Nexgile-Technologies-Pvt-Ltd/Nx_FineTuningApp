"""What the ``registry`` module offers the other modules.

The registry is the one place that says which model versions exist, what each one is
made of, and what state it is in. Import this file, never
``nx_engine.modules.registry``. It needs nothing outside the standard library and the
``security`` contract, which defines ``Actor``.

The calls most modules need:

    registry.register(new_version)                 training, distil: one finished run
    registry.get(version_id)                       everyone
    registry.set_status(version_id, status, ...)   serving, router: after traffic moved
    registry.can_serve(version_id)                 router: may this version get traffic now?
    registry.check_load(version_id, purpose, ...)  serving, evaluation: before every load
    registry.trace(id, direction)                  lineage, both ways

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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Protocol, runtime_checkable

from nx_engine.contracts.security import Actor

DEFAULT_LIMIT = 50
MAX_LIMIT = 200

#: Topics published on ``core.events``. The data is made by ``as_dict()``.
TOPIC_VERSION_REGISTERED = "registry.version.registered"
TOPIC_STATUS_CHANGED = "registry.version.status_changed"
TOPIC_VERSION_DAMAGED = "registry.version.damaged"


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


class Method(StrEnum):
    """How a version was made. TRN-2, TRN-11, DST-4 and DST-9 name these."""

    SFT_LORA = "sft_lora"
    SFT_QLORA = "sft_qlora"
    SFT_DORA = "sft_dora"
    SFT_FULL = "sft_full"
    DPO = "dpo"
    KTO = "kto"
    ORPO = "orpo"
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

    @property
    def name(self) -> str:
        """What a person sees, for example "v3"."""
        return f"v{self.number}"

    @property
    def is_adapter(self) -> bool:
        """True when it needs its base model to run."""
        return any(f.role is FileRole.ADAPTER for f in self.files)

    def as_dict(self) -> dict[str, object]:
        """The data of ``TOPIC_VERSION_REGISTERED`` and ``TOPIC_VERSION_DAMAGED``."""
        return {
            "version_id": self.id,
            "line_id": self.line_id,
            "project_id": self.project_id,
            "number": self.number,
            "status": self.status.value,
            "health": self.health.value,
            "reason": self.health_reason,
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


class VersionDamagedError(RegistryError):
    code = "registry.version_damaged"
    status = 409
    next_step = "Restore the file from a backup or import it again, then check the version."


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
        """The version to go back to: the one that was live last and is not damaged."""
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

        ``expected_revision`` is the ``revision`` you saw. With it, a change by somebody
        else in between raises StatusConflictError.

        Raises StatusChangeRefusedError, StatusConflictError, NotReleasedError (for
        ``SHADOW``, ``CANARY`` and ``LIVE``), VersionDamagedError, VersionNotFoundError.
        """
        ...

    def can_serve(self, version_id: str) -> ServeCheck:
        """Whether the version may answer real users now: it is released, the release has
        not ended, and it is not damaged. Fast enough to ask for each policy change, but
        it does not read the files. Raises VersionNotFoundError."""
        ...

    def check_files(self, version_id: str) -> Version:
        """Read every file and compare its digest. Sets or clears ``DAMAGED``."""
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


def _word(status: VersionStatus) -> str:
    return status.value.replace("_", " ")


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
    "MAX_LIMIT",
    "TAKES_TRAFFIC",
    "TOPIC_STATUS_CHANGED",
    "TOPIC_VERSION_DAMAGED",
    "TOPIC_VERSION_REGISTERED",
    "Actor",
    "BaseModel",
    "BaseModelMismatchError",
    "DatasetRef",
    "DatasetRole",
    "Direction",
    "FileChangedError",
    "FileRole",
    "Health",
    "InvalidCursorError",
    "InvalidVersionError",
    "KeyNotTrustedError",
    "LinkReport",
    "LoadPermit",
    "LoadPurpose",
    "LoadRefusedError",
    "Method",
    "NewVersion",
    "NodeKind",
    "NotReleasedError",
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
    "VersionNotFoundError",
    "VersionOrigin",
    "VersionPage",
    "VersionStatus",
    "explain_refusal",
    "weights_digest",
]
