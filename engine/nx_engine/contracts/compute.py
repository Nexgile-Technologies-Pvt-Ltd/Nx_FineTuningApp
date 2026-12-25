"""What the `compute` module offers the other modules.

Other modules mostly need these calls:

    compute.probe()                        what this computer has, and what it can run
    compute.estimate(run_spec)             memory, disk, time and cost before a start
    compute.submit(run_spec, target_id, ...)  start a run here or on a GPU server
    compute.require_pack(kind)             the folder and the programs of an add-on pack

`run_spec` is a parsed run file (`nx.run/v1`, owned by `training`). A module that
has no run file yet, such as `fit`, passes a `Workload` to `estimate` instead.

A value that could not be read is None, which means "unknown". It is never zero.
Sizes are whole bytes. Times are UTC. Money is whole millionths of the currency
unit.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

TOPIC_RUN_CHANGED = "compute.run_changed"
"""With `run_id` and the new `state` of the run."""
TOPIC_RUN_PROGRESS = "compute.run_progress"
"""With `run_id` and the `number` of its newest event. Read them with `events`. When several come
close together, only the newest one goes out, and none is saved."""

RunSpec = Mapping[str, object]
"""A parsed `nx.run/v1` file: `training.RunSpec.model_dump(mode="json", by_alias=True)`."""

LOCAL_TARGET_ID = "local"
"""The target that stands for this computer. It is always there."""


class OperatingSystem(StrEnum):
    WINDOWS = "windows"
    MACOS = "macos"
    LINUX = "linux"
    OTHER = "other"


class GpuVendor(StrEnum):
    NVIDIA = "nvidia"
    APPLE = "apple"
    AMD = "amd"
    INTEL = "intel"
    OTHER = "other"


class Method(StrEnum):
    """What a user can do with a model on a computer."""

    CHAT = "chat"
    LORA = "lora"
    QLORA_8BIT = "qlora_8bit"
    QLORA_4BIT = "qlora_4bit"
    DPO = "dpo"


class Ability(StrEnum):
    RUNS = "runs"
    RUNS_SLOWLY = "runs_slowly"
    DOES_NOT_RUN = "does_not_run"
    UNKNOWN = "unknown"
    """A value that decides it could not be read. `Verdict.missing` names it."""


class FitResult(StrEnum):
    FITS = "fits"
    MAY_NOT_FIT = "may_not_fit"
    """The estimate is within 10% of the limit."""
    DOES_NOT_FIT = "does_not_fit"
    UNKNOWN = "unknown"


class RunState(StrEnum):
    """The six job states in docs/architecture.md."""

    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def is_final(self) -> bool:
        return self in (RunState.SUCCEEDED, RunState.FAILED, RunState.CANCELLED)


class TargetKind(StrEnum):
    LOCAL = "local"
    SSH = "ssh"
    CLUSTER = "cluster"
    """The GPUs of the cluster of the team server, with a queue for each business unit."""


class RunPriority(StrEnum):
    """Of a run on the cluster of the team server (TRN-10). An urgent run interrupts runs of the
    same business unit at a checkpoint. It never takes GPUs from the share of another unit."""

    LOW = "low"
    NORMAL = "normal"
    URGENT = "urgent"


class PackKind(StrEnum):
    TRAINER = "trainer"
    """The training worker with PyTorch, for NVIDIA GPUs."""
    TRAINER_MLX = "trainer_mlx"
    """The training worker with MLX, for Apple Silicon."""
    MODEL_SERVER = "model_server"
    """The llama.cpp server and the converter from safetensors."""
    GPU_SERVER = "gpu_server"
    """vLLM, for Linux with an NVIDIA GPU. It answers many requests at once."""
    DOCUMENTS = "documents"
    """The document parser."""


class PackState(StrEnum):
    NOT_INSTALLED = "not_installed"
    INSTALLING = "installing"
    READY = "ready"
    DAMAGED = "damaged"
    """A file is missing or changed. "Repair" brings it back."""
    NOT_AVAILABLE = "not_available"
    """There is no pack of this kind for this computer. `reason` says why."""


class ComputeError(Exception):
    """Every error names a stable code, a plain sentence and a next step."""

    code = "compute.error"
    next_step = "Try again. If it happens again, open Compute and check the computer."

    def __init__(self, detail: str, *, next_step: str | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        if next_step is not None:
            self.next_step = next_step


class RunSpecError(ComputeError):
    """The run file misses something that is needed, or holds a wrong value."""

    code = "compute.run_spec_invalid"
    next_step = "Correct the field that is named, then try again."


class DoesNotFitError(ComputeError):
    """The estimate is over the limit, and no override was given."""

    code = "compute.does_not_fit"
    next_step = "Use the change that is suggested, or start it anyway and give a reason."

    def __init__(
        self, detail: str, *, estimate: Estimate | None = None, next_step: str | None = None
    ) -> None:
        super().__init__(detail, next_step=next_step)
        self.estimate = estimate


class TargetNotFoundError(ComputeError):
    code = "compute.target_not_found"
    next_step = "Choose a computer or a server that is in the list."


class TargetBusyError(ComputeError):
    """Somebody else uses the GPU, or a run is active there."""

    code = "compute.target_busy"
    next_step = "Wait until the GPU is free, or choose another target."


class TargetUnreachableError(ComputeError):
    code = "compute.target_unreachable"
    next_step = "Check the network and the server, then try again."


class ClusterRightsError(ComputeError):
    """The account of the app may not do this in the cluster."""

    code = "compute.cluster_rights"
    next_step = "Ask the administrator of the cluster to give this server the rights for runs."


class RunNotFoundError(ComputeError):
    code = "compute.run_not_found"
    next_step = "Go back to the list of runs and choose one that is there."


class RunStateError(ComputeError):
    """The run is in a state in which this is not possible."""

    code = "compute.run_state"
    next_step = "Look at the state of the run first."


class PackMissingError(ComputeError):
    code = "compute.pack_missing"
    next_step = "Open Compute, choose Add-on packs and install it."


class PackError(ComputeError):
    """A pack could not be installed, repaired or removed."""

    code = "compute.pack_failed"
    next_step = "Try again. What was already downloaded and checked is kept."


class PackNotTrustedError(PackError):
    """The signature or a digest is wrong. Nothing was installed."""

    code = "compute.pack_not_trusted"
    next_step = "Download the pack again from the official address. Do not use this file."


# --- probe -----------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class Gpu:
    id: str
    """Stays the same between two checks, for example the UUID of an NVIDIA GPU."""
    vendor: GpuVendor
    name: str
    memory_total_bytes: int | None = None
    memory_free_bytes: int | None = None
    """What other programs leave free. This decides, not the total."""
    shares_system_memory: bool = False
    """True on Apple Silicon and on GPUs inside the processor."""
    driver_version: str | None = None
    compute_capability: str | None = None
    """NVIDIA only, for example "8.9". It decides whether PyTorch still supports the GPU."""
    can_train: bool = False
    can_serve: bool = False
    problem: str | None = None
    """Why it cannot train, in words, for example a driver that is too old."""
    next_step: str | None = None


def price_name(gpu: Gpu) -> str:
    """The name of this GPU in the price book: "NVIDIA GeForce RTX 4090" is
    "nvidia-geforce-rtx-4090"."""
    return re.sub(r"[^a-z0-9]+", "-", gpu.name.casefold()).strip("-")


@dataclass(frozen=True, slots=True, kw_only=True)
class Machine:
    """What was found. None means "unknown"."""

    os: OperatingSystem
    os_version: str | None = None
    architecture: str | None = None
    processor: str | None = None
    cores: int | None = None
    memory_total_bytes: int | None = None
    memory_free_bytes: int | None = None
    disk_total_bytes: int | None = None
    disk_free_bytes: int | None = None
    is_virtual: bool | None = None
    is_remote_session: bool | None = None
    gpus: Sequence[Gpu] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class Verdict:
    """One line of the table: this method, with a model of this size."""

    method: Method
    model_size: str
    """In words, for example "8B"."""
    parameters: int
    ability: Ability
    reason: str
    missing: str | None = None
    """What is missing when it does not run, for example "7 GB of GPU memory"."""
    alternatives: Sequence[str] = ()
    """What to do instead. Never empty when `ability` is DOES_NOT_RUN."""
    needed_bytes: int | None = None
    available_bytes: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ProbeReport:
    machine: Machine
    chosen_gpu_id: str | None
    """The GPU that runs use. The strongest one, unless the user chose another."""
    chosen_by_user: bool
    verdicts: Sequence[Verdict]
    notes: Sequence[str] = ()
    """Things the user should know, such as a value that could not be read."""
    changes: Sequence[str] = ()
    """What is different from the last check, for example a GPU that is gone."""
    checked_at: datetime
    duration_ms: int

    @property
    def chosen_gpu(self) -> Gpu | None:
        return next((g for g in self.machine.gpus if g.id == self.chosen_gpu_id), None)


# --- estimate --------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelShape:
    """The numbers of a model that decide how much memory it needs."""

    parameters: int
    layers: int | None = None
    hidden_size: int | None = None
    attention_heads: int | None = None
    key_value_heads: int | None = None
    intermediate_size: int | None = None
    vocabulary_size: int | None = None
    head_size: int | None = None
    """Left out, it is hidden_size ÷ attention_heads."""
    ties_embeddings: bool | None = None
    """True when the input and the output share one table."""
    architecture: str | None = None
    """As in the model's config.json. Unknown types get a careful estimate."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Workload:
    """What `estimate` needs to know, for a caller that has no run file yet."""

    model: ModelShape
    method: Method = Method.LORA
    weight_bits: int = 16
    """16, 8 or 4 (TRN-17)."""
    adapter_rank: int = 16
    batch_size: int = 1
    gradient_accumulation: int = 1
    rows: int | None = None
    epochs: float = 1.0
    average_tokens: int | None = None
    longest_tokens: int = 2048
    """The longest row decides the memory, not the average one."""
    gradient_checkpointing: bool = True
    checkpoints_kept: int = 2
    teacher: ModelShape | None = None
    """A teacher that is loaded on the same card."""
    teacher_bits: int = 16


@dataclass(frozen=True, slots=True, kw_only=True)
class EstimatePart:
    name: str
    """weights, adapters, gradients, optimiser, activations, cache, reference,
    teacher or overhead for memory. model, checkpoints or result for disk."""
    label: str
    bytes: int
    formula: str
    """With the numbers filled in, so that a user can follow it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Suggestion:
    """The smallest change that would make the run fit."""

    text: str
    changes: Mapping[str, object]
    """Fields of the run file and their new values."""
    memory_bytes: int
    """The estimate with this change."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TimeEstimate:
    low_seconds: int | None = None
    high_seconds: int | None = None
    basis: str = "unknown"
    """Where it comes from, in words: a trial on this GPU, or why it is unknown."""


@dataclass(frozen=True, slots=True, kw_only=True)
class CostEstimate:
    low_micros: int | None = None
    high_micros: int | None = None
    currency: str | None = None
    basis: str = "unknown"


@dataclass(frozen=True, slots=True, kw_only=True)
class Estimate:
    target_id: str
    fit: FitResult
    headline: str
    """One sentence with the numbers, for the top of the screen."""
    memory: Sequence[EstimatePart]
    memory_bytes: int
    memory_limit_bytes: int | None
    """The free memory of the GPU, not its total."""
    disk: Sequence[EstimatePart]
    disk_bytes: int
    disk_free_bytes: int | None
    time: TimeEstimate
    cost: CostEstimate
    warnings: Sequence[str] = ()
    suggestion: Suggestion | None = None

    @property
    def is_blocked(self) -> bool:
        """A run like this needs an override to start."""
        return self.fit is FitResult.DOES_NOT_FIT


# --- targets and runs ------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class Target:
    id: str
    kind: TargetKind
    name: str
    gpus: Sequence[Gpu] = ()
    is_reachable: bool | None = None
    """None when it was not checked yet."""
    checked_at: datetime | None = None
    problem: str | None = None
    next_step: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Override:
    """Starts a run although the estimate says that it does not fit."""

    reason: str
    actor: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ComputeRun:
    id: str
    target_id: str
    state: RunState
    created_at: datetime
    started_at: datetime | None = None
    ended_at: datetime | None = None
    job_id: str | None = None
    run_dir: Path | None = None
    """The folder of the run on this computer. The result is in its `adapter/`."""
    reason: str | None = None
    """Why it failed, waits or was stopped, in words a user can act on."""
    next_step: str | None = None
    gpu_seconds: int = 0
    connected: bool = True
    """False while the line to a server is down. The run goes on there."""
    step: str | None = None
    """What the app does for a run on a server while the worker does nothing, such as
    "Sending the model and the data to GPU server: 1.2 GB of 4 GB". While the line is down,
    it says why."""
    priority: RunPriority = RunPriority.NORMAL
    interruptions: int = 0
    """How often another run took its GPU on the cluster. It is then QUEUED again, `reason` says
    by whom, and it goes on from its last checkpoint."""
    expected_start: datetime | None = None
    """For a run that waits on the cluster. None when nobody can say it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RunEvent:
    """One line that the worker wrote, with its place in the file."""

    run_id: str
    number: int
    """The `seq` of the event. Pass the last one you saw to `events`."""
    data: Mapping[str, object]
    """The line as the worker wrote it. `training.parse_event` reads it."""


# --- packs -----------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class InstalledPack:
    kind: PackKind
    version: str
    root: Path
    programs: Mapping[str, Path] = field(default_factory=dict)
    """Full paths by name, for example "python" or "llama-server"."""


class PackProgram(Protocol):
    """A program of a pack that was started. It outlives the app until `end`."""

    @property
    def key(self) -> str:
        """Store it, and pass it to `find_program` after a restart of the app."""
        ...

    def is_running(self) -> bool: ...

    @property
    def exit_code(self) -> int | None:
        """None while it runs, and when it was started before the app was."""
        ...

    def end(self) -> bool:
        """Stop it at once, with all that it has started. True when all of it is gone."""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class PackProgress:
    step: str
    """In words, for example "Downloading"."""
    done_bytes: int = 0
    total_bytes: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class PackVersion:
    """One installed version of a pack."""

    version: str
    bytes: int
    damaged_files: int = 0
    used_by: Sequence[str] = ()
    """Runs that still need this version."""


@dataclass(frozen=True, slots=True, kw_only=True)
class PackStatus:
    kind: PackKind
    name: str
    state: PackState
    installed_versions: Sequence[str] = ()
    newest_version: str | None = None
    """The version that this app offers for this computer."""
    download_bytes: int | None = None
    """What still has to be loaded for the newest version."""
    installed_bytes: int | None = None
    """What is on the disk now, or what the newest version would need."""
    versions: Sequence[PackVersion] = ()
    hosts: Sequence[str] = ()
    """Where the newest version comes from. Show them before `install_pack`."""
    licences: Sequence[str] = ()
    """The licences of its parts. One that is not open source comes first."""
    progress: PackProgress | None = None
    job_id: str | None = None
    reason: str | None = None
    next_step: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ClusterAddress:
    """A Kubernetes cluster of the customer, and the account that the app has there."""

    api: str
    """Such as "https://10.0.0.1:6443"."""
    token: str = field(repr=False)
    certificate: str | None = None
    """The text of the certificate that signs for the cluster (PEM). None: a public one does."""
    note: str = "A Kubernetes cluster"
    """Stands beside the address on the screen of the allowed connections."""


class ClusterReply(Protocol):
    @property
    def status(self) -> int: ...

    @property
    def headers(self) -> Mapping[str, str]:
        """With names in small letters."""
        ...

    def pieces(self) -> Iterator[bytes]: ...


class ClusterApi(Protocol):
    """The few calls of the Kubernetes API that the app needs. A path begins with "/api". Every
    call raises a ComputeError when the cluster does not answer or does not allow it."""

    def get(self, path: str) -> dict[str, Any] | None:
        """None when it does not exist."""
        ...

    def list(
        self, path: str, labels: Mapping[str, str] | None = None
    ) -> Sequence[dict[str, Any]]: ...

    def create(self, path: str, thing: dict[str, Any]) -> dict[str, Any] | None:
        """None when something with this name exists."""
        ...

    def apply(self, path: str, thing: dict[str, Any]) -> dict[str, Any]:
        """Make it, or change it to this."""
        ...

    def delete(self, path: str) -> None:
        """With everything that belongs to it. Also fine when it does not exist."""
        ...

    def send(
        self,
        method: str,
        path: str,
        content: bytes = b"",
        *,
        headers: Mapping[str, str] | None = None,
        seconds: float = 15.0,
    ) -> tuple[int, bytes]:
        """Through the API to a program in a pod. Returns its status and its answer."""
        ...

    def stream(
        self, method: str, path: str, content: bytes, *, headers: Mapping[str, str], seconds: float
    ) -> AbstractContextManager[ClusterReply]:
        """Like `send`, piece by piece. Many threads can do this at the same time."""
        ...

    def close(self) -> None: ...


@runtime_checkable
class Compute(Protocol):
    def probe(self, *, refresh: bool = False) -> ProbeReport:
        """What this computer has and what it can run. Returns the last check,
        or makes one when there is none or `refresh` is set. It needs no
        network and ends within 10 seconds."""
        ...

    def gpu_use(self, gpu_id: str) -> float | None:
        """How busy a GPU of this computer is now, from 0 to 100, with all programs on it. None
        when its driver does not say it. It can take a second."""
        ...

    def estimate(self, run_spec: RunSpec | Workload, target_id: str = LOCAL_TARGET_ID) -> Estimate:
        """Memory, disk, time and cost. Raises RunSpecError and TargetNotFoundError."""
        ...

    def submit(
        self,
        run_spec: RunSpec,
        target_id: str = LOCAL_TARGET_ID,
        *,
        run_id: str,
        run_dir: Path,
        model_dir: Path,
        teacher_dirs: Sequence[Path] = (),
        override: Override | None = None,
    ) -> ComputeRun:
        """Queue a run. `run_dir` is the prepared folder of `training.RunFolder`, and
        `model_dir` holds the base model. `teacher_dirs` holds each teacher of on-policy
        distillation, in the order of `RunSpec.teachers`. For a server, all are copied there,
        and what the worker writes comes back into `run_dir`.

        The same `run_id` twice returns the first run. Raises DoesNotFitError without
        an override, RunSpecError, TargetNotFoundError and PackMissingError."""
        ...

    def get_run(self, run_id: str) -> ComputeRun:
        """Raises RunNotFoundError."""
        ...

    def events(self, run_id: str, *, after: int = 0, limit: int = 1000) -> Sequence[RunEvent]:
        """The worker's events after number `after`, oldest first. TOPIC_RUN_PROGRESS says
        that there are new ones."""
        ...

    def pause(self, run_id: str) -> ComputeRun:
        """Stop at the next checkpoint and keep it. Raises RunStateError."""
        ...

    def resume(self, run_id: str) -> ComputeRun:
        """Go on from the last checkpoint. Raises RunStateError."""
        ...

    def cancel(self, run_id: str) -> ComputeRun:
        """Stop now. A run that has ended stays as it is."""
        ...

    def run_at_work(self, target_id: str = LOCAL_TARGET_ID) -> ComputeRun | None:
        """The run whose worker uses that computer now, for a warning before something else
        takes the same memory."""
        ...

    def targets(self) -> Sequence[Target]:
        """This computer first, then the servers the user added."""
        ...

    def packs(self) -> Sequence[PackStatus]: ...

    def install_pack(self, kind: PackKind, *, from_file: Path | None = None) -> PackStatus:
        """Start the installation in the background and return at once. Call it only
        when the user said yes: it also allows the addresses in `PackStatus.hosts`.
        Raises PackError."""
        ...

    def require_pack(self, kind: PackKind, version: str | None = None) -> InstalledPack:
        """The newest installed version, or exactly `version`, after a check that
        it is complete. Raises PackMissingError."""
        ...

    def start_program(
        self,
        kind: PackKind,
        program: str,
        arguments: Sequence[str],
        *,
        folder: Path,
        log: Path,
        used_by: str,
        environment: Mapping[str, str] | None = None,
    ) -> PackProgram:
        """Start a program of the newest version of a pack, by its name in
        `InstalledPack.programs`. It runs in `folder` and writes to `log`.

        It sees neither the user's keys nor their own Python and GPU libraries, and it
        cannot use the internet by accident. While it runs, the pack cannot be removed:
        `used_by` says in words why not. Raises PackMissingError and PackError."""
        ...

    def open_cluster(self, address: ClusterAddress, *, for_questions: bool = False) -> ClusterApi:
        """Work with a cluster that the user has named, for example to send a model there. The
        user has seen the address and said yes. With `for_questions`, a model there gets
        questions, and the list of connections calls it so. Close it after use."""
        ...

    def find_program(self, key: str) -> PackProgram | None:
        """The program that is still running from before, or None."""
        ...
