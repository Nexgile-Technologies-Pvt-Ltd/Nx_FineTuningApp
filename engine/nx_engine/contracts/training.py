"""What the `training` module offers the other modules.

Five things live here, and each has its own section below:

1. The run file, `nx.run/v1`. It holds the choices for one run and nothing else, so
   the same choices always give the same bytes. It never holds a run ID, a time, a
   path on somebody's computer or a secret.
2. The run folder: which file a worker reads and which it writes.
3. The events a worker writes, one JSON object per line, and how to read them safely.
4. What a checkpoint says about itself. Workers write it, and the engine reads it for a fork.
5. The run record: what really happened, for TRN-9.

A worker is a separate process. It gets a run folder, writes `events.jsonl` and
`record.json` into it, and never opens the database:

    python -I -m nx_trainer --run-dir <run folder> --model-dir <base model folder>

`--teacher-dir <folder>` is there too when a stage has a teacher, once for each teacher, in the
order in which the run file names them for the first time.

Pause and cancel go through `control.json` in the same folder. Signals would be shorter,
but Windows has no polite one, and a file also works over SSH.

This file needs only Python, pydantic and PyYAML, because the workers import it too.
"""

from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import re
import tempfile
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import IntEnum, StrEnum
from pathlib import Path, PurePosixPath
from types import TracebackType
from typing import Annotated, Any, Literal, Protocol, Self, cast, runtime_checkable

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    StrictInt,
    TypeAdapter,
    ValidationError,
    computed_field,
    model_validator,
)

RUN_SCHEMA = "nx.run/v1"
INPUTS_SCHEMA = "nx.run-inputs/v1"
EVENTS_SCHEMA = "nx.run-events/v1"
RECORD_SCHEMA = "nx.run-record/v1"
CONTROL_SCHEMA = "nx.run-control/v1"

MAX_RUN_FILE_BYTES = 256 * 1024
"""A run file is about 2 KB. Anything much larger is not a run file."""


# --------------------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------------------


class TrainingError(Exception):
    """Every error names a stable code, a plain sentence and a next step."""

    code = "training.error"
    next_step = "Try again. If it happens again, look at the run log."
    status = 422
    """The HTTP status of the API's answer."""

    def __init__(
        self,
        detail: str,
        *,
        code: str | None = None,
        next_step: str | None = None,
        status: int | None = None,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        if status is not None:
            self.status = status
        if code is not None:
            self.code = code
        if next_step is not None:
            self.next_step = next_step


@dataclass(frozen=True, slots=True)
class FieldProblem:
    """One wrong value. `field` is written as in the file, such as `stages[0].settings.epochs`."""

    field: str
    problem: str

    def __str__(self) -> str:
        return f"{self.field}: {self.problem}" if self.field else self.problem


class RunFileError(TrainingError):
    """The run file cannot be used. `problems` names every field that is wrong."""

    code = "training.run_file_invalid"
    next_step = "Correct the fields that are named here, then try again."

    def __init__(
        self,
        problems: Sequence[FieldProblem],
        *,
        code: str | None = None,
        next_step: str | None = None,
    ) -> None:
        self.problems = tuple(problems)
        super().__init__(
            "The run file cannot be used. " + " ".join(f"{p}." for p in self.problems),
            code=code,
            next_step=next_step,
        )


class RunNotFoundError(TrainingError):
    code = "training.run_not_found"
    status = 404
    next_step = "Go back to the list of runs and choose one that is there."


class RunStateError(TrainingError):
    """The run is in a state that does not allow this, such as pausing a finished run."""

    code = "training.wrong_state"
    status = 409
    next_step = "Reload the run to see its present state."


class DatasetChangedError(TrainingError):
    code = "training.dataset_digest_mismatch"
    status = 409
    next_step = "Choose the dataset version again, and start a new run from it."


# --------------------------------------------------------------------------------------
# Small types
# --------------------------------------------------------------------------------------

_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_COMMIT = re.compile(r"[0-9a-f]{40}")
_MODEL_ID = re.compile(r"[A-Za-z0-9][\w.-]*(/[A-Za-z0-9][\w.-]*)?", re.ASCII)
_ABSOLUTE = re.compile(r"(?:[A-Za-z]:[\\/]|[\\/]|~[\\/]|~$|file:)", re.ASCII)

# Shapes of well-known keys. This list cannot be complete. The real protection is that
# the file has no field for a secret, and that unknown fields are refused.
_SECRETS = re.compile(
    r"""
      \bhf_[A-Za-z0-9]{20,}
    | \bsk-[A-Za-z0-9_-]{20,}
    | \bxai-[A-Za-z0-9]{20,}
    | \b(?:AKIA|ASIA)[0-9A-Z]{16}\b
    | \bAIza[0-9A-Za-z_-]{35}
    | \bgh[pousr]_[A-Za-z0-9]{20,}
    | \bgithub_pat_[A-Za-z0-9_]{20,}
    | \bglpat-[A-Za-z0-9_-]{20,}
    | \bxox[abeoprs]-[A-Za-z0-9-]{10,}
    | \beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}
    | -----BEGIN[ A-Z]*PRIVATE[ ]KEY-----
    | [a-z][a-z0-9+.-]*://[^\s/:@]+:[^\s/@]+@
    """,
    re.VERBOSE,
)


def _match(pattern: re.Pattern[str], text: str, message: str) -> str:
    if not pattern.fullmatch(text):
        raise ValueError(message)
    return text


def _relative(text: str) -> str:
    if _ABSOLUTE.match(text) or "\\" in text or ".." in text.split("/") or not text.strip():
        raise ValueError("must be a relative path with forward slashes and without '..'")
    return PurePosixPath(text).as_posix()


def _not_bool(value: object) -> object:
    if isinstance(value, bool):
        raise ValueError("must be a number")
    return value


def _digest(text: str) -> str:
    if re.fullmatch(r"[0-9a-f]{64}", text):
        text = f"sha256:{text}"
    return _match(_DIGEST, text, "must be 'sha256:' and 64 lowercase hex digits")


Digest = Annotated[str, AfterValidator(_digest)]
"""`sha256:` and 64 hex digits. The bare digits, as `datasets` and `registry` write them, are
accepted and get the prefix, so that one content has one spelling here."""
Commit = Annotated[
    str,
    AfterValidator(
        lambda t: _match(
            _COMMIT, t, "must be a full commit of 40 hex digits, not a branch or a tag"
        )
    ),
]
ModelId = Annotated[
    str,
    AfterValidator(
        lambda t: _match(_MODEL_ID, t, "must be a catalogue ID such as 'publisher/model'")
    ),
]
RelativePath = Annotated[str, AfterValidator(_relative)]
Number = Annotated[float, BeforeValidator(_not_bool), Field(allow_inf_nan=False)]
"""A finite number. Text such as `1e-5` is accepted: YAML 1.1 reads it as text, not as a number."""

Text = Annotated[str, Field(min_length=1, max_length=200)]


class _Choices(BaseModel):
    """Part of the run file. Unknown fields are refused, so a typing mistake cannot pass."""

    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)


class _Report(BaseModel):
    """Written by a worker. Unknown fields are ignored, so that an older app can still
    read what a newer worker wrote."""

    model_config = ConfigDict(extra="ignore", frozen=True)


# --------------------------------------------------------------------------------------
# 1. The run file
# --------------------------------------------------------------------------------------


class Method(StrEnum):
    SFT = "sft"
    """Supervised tuning: learn to give the answers in the dataset."""
    DPO = "dpo"
    """Preference tuning: learn which of two answers is better."""
    KTO = "kto"
    """Preference tuning from single answers that are good or bad, without pairs."""
    ORPO = "orpo"
    """Learn the better answer, and its difference from the worse one, in one go."""
    CONTINUED_PRETRAINING = "continued_pretraining"
    """Learn plain text, every word of it, and not only answers."""
    GRPO = "grpo"
    """Reinforcement tuning (TRN-13): the model writes several answers to each question, graders
    score them, and it learns to write the ones that pass. `Stage.grader` names the graders."""
    DISTIL_ON_POLICY = "distil_on_policy"
    """The model answers the questions itself, and learns how a larger model would have gone on at
    each word. Only the questions of the dataset are used."""

    @property
    def short_name(self) -> str:
        """As people write it in a sentence."""
        plain = {
            Method.CONTINUED_PRETRAINING: "continued pretraining",
            Method.DISTIL_ON_POLICY: "on-policy distillation",
        }
        return plain.get(self) or self.value.upper()

    @property
    def compares(self) -> bool:
        """Learns from good and bad answers. Its strength is `settings.beta`."""
        return self in (Method.DPO, Method.KTO, Method.ORPO)

    @property
    def needs_reference(self) -> bool:
        """Compares the model with a frozen copy of how it was at the start."""
        return self in (Method.DPO, Method.KTO)


EXPERIMENTAL = frozenset({Method.ORPO})
"""Methods that TRL 1.20.0 keeps in `trl.experimental`, which "may change (or be removed) in any
release without deprecation". A test of the worker compares this with the installed version. When
a method is gone one day it stays in `Method`, so that old runs can still be read."""


class AdapterType(StrEnum):
    """What is trained."""

    LORA = "lora"
    DORA = "dora"
    """LoRA that also learns how large each weight is."""
    NONE = "none"
    """No adapter: every weight of the model is trained. The result is a whole model, and rank,
    alpha, dropout and layers have no meaning."""


def tuning_name(kind: AdapterType, weights_bits: int) -> str:
    """The name people use, such as QLoRA for an adapter on weights in 8 or 4 bits."""
    if kind is AdapterType.NONE:
        return "Full tuning"
    return ("" if weights_bits == 16 else "Q") + ("DoRA" if kind is AdapterType.DORA else "LoRA")


class ComputeFormat(StrEnum):
    """The number format for the calculations. The adapter trains in it."""

    AUTO = "auto"
    """The worker picks the best one that the device supports, and reports which."""
    BF16 = "bf16"
    FP16 = "fp16"
    FP32 = "fp32"


class Scheduler(StrEnum):
    LINEAR = "linear"
    COSINE = "cosine"
    CONSTANT = "constant"


class TargetKind(StrEnum):
    LOCAL_NVIDIA = "local_nvidia"
    LOCAL_APPLE = "local_apple"
    LOCAL_CPU = "local_cpu"
    """For tests with the tiny model. Far too slow for real models."""
    SSH = "ssh"
    """A Linux GPU server. `Target.id` is the saved connection, never an address."""
    CLUSTER = "cluster"
    """The GPUs of the cluster of the team server (TRN-10). `Target.id` is the ID of the target in
    `compute`, "cluster"."""


ON_A_SERVER = frozenset({TargetKind.SSH, TargetKind.CLUSTER})
"""Not this computer: Linux, NVIDIA GPUs, and a price of `own_gpu:<target id>`."""


class BaseModelRef(_Choices):
    id: ModelId
    commit: Commit


class DatasetRef(_Choices):
    version_id: Text
    digest: Digest


class Adapter(_Choices):
    type: AdapterType = AdapterType.LORA
    rank: Annotated[StrictInt, Field(ge=1, le=1024)] = 16
    alpha: Annotated[StrictInt, Field(ge=1, le=4096)] = 32
    dropout: Annotated[Number, Field(ge=0, lt=1)] = 0.0
    target_modules: Literal["all-linear"] | tuple[Text, ...] = "all-linear"
    """`all-linear` means every linear layer except the output layer."""


class Settings(_Choices):
    """The settings of one stage. docs/decisions/E14.6.md gives the source of each default."""

    epochs: Annotated[Number, Field(gt=0, le=1000)] = 3.0
    max_steps: Annotated[StrictInt, Field(ge=1)] | None = None
    """Stops after this many steps, whatever `epochs` says."""
    learning_rate: Annotated[Number, Field(gt=0, le=1)] = 2e-4
    scheduler: Scheduler = Scheduler.LINEAR
    warmup_ratio: Annotated[Number, Field(ge=0, lt=1)] = 0.05
    batch_size: Annotated[StrictInt, Field(ge=1, le=4096)] = 2
    """Rows that are on the GPU at the same moment."""
    gradient_accumulation: Annotated[StrictInt, Field(ge=1, le=4096)] = 8
    """Batches that are added up before one step. Batch size x this = rows per step."""
    max_length: Annotated[StrictInt, Field(ge=8, le=1_048_576)] = 2048
    """Tokens. Longer rows are cut at the end, and the worker reports how many."""
    weight_decay: Annotated[Number, Field(ge=0, le=1)] = 0.0
    max_grad_norm: Annotated[Number, Field(gt=0)] = 1.0
    gradient_checkpointing: StrictBool = True
    """Saves memory by calculating some values twice."""
    beta: Annotated[Number, Field(gt=0, le=10)] | None = None
    """Only for methods that compare answers. DPO and KTO: how close the model stays to where it
    started. ORPO: how much the difference counts beside the better answer."""


class GraderRef(_Choices):
    """The graders of a test set of `evaluation` (E16.2), which score each answer of reinforcement
    tuning. A run may start only after they passed their own test (TRN-13)."""

    test_set_id: Text
    test_set_version: Annotated[StrictInt, Field(ge=1)]
    test_id: Text
    """The grader test that passed, as the engine keeps it."""


class Reinforcement(_Choices):
    """The settings that only reinforcement tuning has. docs/decisions/E14.11.md gives the source
    of each default."""

    answers_per_question: Annotated[StrictInt, Field(ge=2, le=64)] = 8
    """The answers that are compared with each other. Batch size x gradient accumulation must be
    a multiple of it."""
    max_answer_tokens: Annotated[StrictInt, Field(ge=16, le=32_768)] = 512
    """Longer answers are cut there, and do not count in the loss."""
    temperature: Annotated[Number, Field(gt=0, le=2)] = 1.0
    check_questions: Annotated[StrictInt, Field(ge=1, le=1000)] = 16
    """Validation questions that the model answers at each check, for the test score."""
    stop_after_falls: Annotated[StrictInt, Field(ge=2, le=20)] = 3
    """Checks in a row in which the reward rose and the test score fell. Then the run stops."""


class ToolsRef(_Choices):
    """Simulated tools for a tool-using agent (TRN-14). The model calls them over several turns,
    and they answer from `nx.tools/v1`, never from a real system."""

    tool_set_id: Text
    digest: Digest
    """Of the tool set, as the engine keeps it. Other tools make another run."""
    max_turns: Annotated[StrictInt, Field(ge=1, le=32)] = 6
    """Answers with tool calls in one conversation. A conversation that still calls a tool then
    ends unfinished and gets no reward."""


class StartFrom(_Choices):
    """An adapter from an earlier run. Training continues from it."""

    run_id: Text
    adapter_digest: Digest


class Divergence(StrEnum):
    """How the difference between two models is measured, word by word."""

    REVERSE_KL = "reverse_kl"
    """The model learns to leave out what the teacher would not say."""
    FORWARD_KL = "forward_kl"
    """The model learns to cover everything that the teacher could say."""
    JENSEN_SHANNON = "jensen_shannon"
    """Half of both."""


class Teacher(_Choices):
    """The model that `distil_on_policy` learns from. It has to have the same vocabulary as the
    base model, and it is on the same device for the whole stage."""

    model: BaseModelRef
    adapter: StartFrom | None = None
    """The adapter of an earlier run, when a model of one's own teaches. `model` is its base."""
    weights_bits: Literal[16, 8, 4] = 16
    divergence: Divergence = Divergence.REVERSE_KL
    temperature: Annotated[Number, Field(gt=0, le=2)] = 1.0
    """Of the answers that the model writes, and of the comparison with the teacher."""
    longest_answer: Annotated[StrictInt, Field(ge=8, le=32_768)] = 512
    """Tokens. The model stops there, whether its answer is complete or not."""


class Stage(_Choices):
    method: Method
    dataset: DatasetRef
    settings: Settings = Settings()
    tools: ToolsRef | None = None
    """Only for reinforcement tuning: the model learns to use these simulated tools."""
    grader: GraderRef | None = None
    """Only for reinforcement tuning. A run starts only with graders that passed their test, so
    the engine refuses one without them (`training.no_graders`). The run file itself may leave
    them out, so that it can be written before the graders are tested."""
    reinforcement: Reinforcement | None = None
    """Only for reinforcement tuning. Left out: the defaults."""

    @property
    def reinforcement_settings(self) -> Reinforcement | None:
        """The settings of reinforcement tuning. None for every other method."""
        if self.method is not Method.GRPO:
            return None
        return self.reinforcement or Reinforcement()

    @model_validator(mode="after")
    def _graders_belong_to_reinforcement(self) -> Self:
        if self.method is not Method.GRPO:
            for name, value in (
                ("grader", self.grader),
                ("reinforcement", self.reinforcement),
                ("tools", self.tools),
            ):
                if value is not None:
                    raise ValueError(f"{name} is only for the method 'grpo'. Leave it out")
        if (reinforcement := self.reinforcement_settings) is not None:
            rows = self.settings.batch_size * self.settings.gradient_accumulation
            answers = reinforcement.answers_per_question
            if rows % answers:
                raise ValueError(
                    f"settings.batch_size x settings.gradient_accumulation ({rows}) must be a "
                    f"multiple of reinforcement.answers_per_question ({answers}), because the "
                    "answers to one question are compared within one step"
                )
        return self

    teacher: Teacher | None = Field(default=None, exclude_if=lambda teacher: teacher is None)
    """Only for `distil_on_policy`. A run file of any other method does not have it, so its digest
    stays what it was."""

    @model_validator(mode="after")
    def _settings_belong_to_the_method(self) -> Self:
        method, settings = self.method, self.settings
        needs_teacher = method is Method.DISTIL_ON_POLICY
        if needs_teacher and self.teacher is None:
            raise ValueError(f"teacher is needed for the method '{method.value}'")
        if not needs_teacher and self.teacher is not None:
            raise ValueError(
                f"teacher has no meaning for the method '{method.value}'. Leave it out"
            )
        if self.teacher and self.teacher.longest_answer >= settings.max_length:
            raise ValueError(
                "teacher.longest_answer must be less than settings.max_length, because the "
                "question needs room too"
            )
        if method.compares and settings.beta is None:
            raise ValueError(f"settings.beta is needed for the method '{method.value}'")
        if not method.compares and settings.beta is not None:
            raise ValueError(
                f"settings.beta has no meaning for the method '{method.value}'. Leave it out"
            )
        if method is Method.KTO and settings.batch_size < 2:
            raise ValueError(
                "settings.batch_size must be at least 2 for the method 'kto', because it compares "
                "the answers of one batch with each other"
            )
        return self


class ScriptRef(_Choices):
    """A custom training script (TRN-16): the package that runs instead of the worker's own
    training loop, on the same GPUs and with the same limits and records."""

    name: Text
    digest: Digest
    """Of the package file, as it was checked. The run folder holds its unpacked files."""
    gpus: Annotated[StrictInt, Field(ge=1, le=8)] = 1
    """How many GPUs it may use. A script that uses another one is stopped."""


class Precision(_Choices):
    weights_bits: Literal[16, 8, 4] = 16
    """8 and 4 need bitsandbytes on NVIDIA, or a quantised MLX model on a Mac."""
    compute: ComputeFormat = ComputeFormat.AUTO


SMALL_VALIDATION_SET = 50
"""With fewer rows than this the validation loss jumps (proposed, our choice)."""


class Validation(_Choices):
    every_steps: Annotated[StrictInt, Field(ge=1)] | None = None
    """None means ten times per stage, evenly spread."""
    early_stopping: StrictBool = True
    patience: Annotated[StrictInt, Field(ge=1, le=1000)] = 3
    """Stop after this many checks in a row without an improvement."""
    min_change: Annotated[Number, Field(ge=0)] = 0.0
    """A smaller improvement than this does not count."""


class Checkpoints(_Choices):
    every_steps: Annotated[StrictInt, Field(ge=1)] | None = None
    """None means at each validation check."""
    every_minutes: Annotated[Number, Field(gt=0)] | None = None
    keep: Annotated[StrictInt, Field(ge=1, le=100)] = 2
    """The newest ones to keep. The best one is always kept too."""


class Target(_Choices):
    kind: TargetKind
    id: Text | None = None
    """The ID of a saved compute target. None means this computer."""

    @model_validator(mode="after")
    def _ssh_needs_an_id(self) -> Self:
        if self.kind in ON_A_SERVER and self.id is None:
            raise ValueError(f"id is needed for the kind '{self.kind.value}'")
        return self


class RunSpec(_Choices):
    """Everything somebody chose for one run. `dump_run_file` turns it into the file."""

    schema_: Literal["nx.run/v1"] = Field(default="nx.run/v1", alias="schema")
    name: Text
    base_model: BaseModelRef
    start_from: StartFrom | None = None
    adapter: Adapter = Adapter()
    precision: Precision = Precision()
    stages: Annotated[tuple[Stage, ...], Field(min_length=1, max_length=4)]
    """One after the other, each from the adapter of the one before. Usually one stage, or
    `sft` and then `dpo`."""
    validation: Validation = Validation()
    checkpoints: Checkpoints = Checkpoints()
    seed: Annotated[StrictInt, Field(ge=0, le=2**32 - 1)] = 42
    target: Target
    script: ScriptRef | None = None
    """A custom training script trains instead of the worker's own loop (TRN-16). The stages
    still name the data, and their settings are hints for the script. Left out of the file
    when there is none, so that the file and the digest of every other run stay as they were."""

    model_config = ConfigDict(
        extra="forbid", frozen=True, validate_default=True, populate_by_name=True
    )

    @model_validator(mode="after")
    def _no_paths_and_no_secrets(self) -> Self:
        for field, text in _texts(self.model_dump(mode="json", by_alias=True)):
            if _SECRETS.search(text):
                raise ValueError(f"{field} looks like a password or a key. A run file holds none")
            if _ABSOLUTE.match(text) or ".." in re.split(r"[\\/]", text):
                raise ValueError(
                    f"{field} is a path on one computer. A run file must work on every computer"
                )
        return self

    @model_validator(mode="after")
    def _a_whole_model_can_be_trained(self) -> Self:
        if self.adapter.type is not AdapterType.NONE:
            return self
        if self.precision.weights_bits != 16:
            raise ValueError(
                "precision.weights_bits must be 16 when adapter.type is 'none', because weights in "
                f"{self.precision.weights_bits} bits cannot be trained themselves"
            )
        if self.start_from is not None:
            raise ValueError(
                "start_from names an adapter, and with adapter.type 'none' there is none. Leave it "
                "out, or train an adapter"
            )
        for number, stage in enumerate(self.stages):
            if stage.method.needs_reference:
                raise ValueError(
                    f"stages[{number}].method '{stage.method.value}' compares the model with a "
                    "frozen copy of itself, and with adapter.type 'none' that would be a second "
                    "whole model. Train an adapter, or use the method 'orpo'"
                )
        return self

    @model_validator(mode="after")
    def _a_script_has_one_stage(self) -> Self:
        if self.script is not None and len(self.stages) != 1:
            raise ValueError(
                "stages must hold one stage when a script trains the model, because the script "
                "makes one result"
            )
        if self.script is not None and self.stages[0].teacher is not None:
            raise ValueError(
                "stages[0].teacher must be left out when a script trains the model, because a "
                "script gets no teacher"
            )
        return self

    @property
    def tuning_name(self) -> str:
        """What is trained, in the words that people use."""
        return tuning_name(self.adapter.type, self.precision.weights_bits)

    @property
    def teachers(self) -> tuple[BaseModelRef, ...]:
        """Each model that scores answers in a stage, once, in the order of the stages."""
        named = (stage.teacher.model for stage in self.stages if stage.teacher is not None)
        return tuple(dict.fromkeys(named))

    @property
    def digest(self) -> str:
        """The same for two files that make the same choices, whatever their layout."""
        return "sha256:" + hashlib.sha256(dump_run_file(self).encode()).hexdigest()


def _texts(value: object, field: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(value, str):
        yield field, value
    elif isinstance(value, Mapping):
        for key, item in value.items():
            yield from _texts(item, f"{field}.{key}" if field else str(key))
    elif isinstance(value, Sequence):
        for number, item in enumerate(value):
            yield from _texts(item, f"{field}[{number}]")


class _RunFileLoader(yaml.SafeLoader):
    """YAML without its traps: no repeated key, and no anchors that can blow up in memory."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        event = self.peek_event()  # type: ignore[no-untyped-call]
        if isinstance(event, yaml.AliasEvent):
            raise yaml.constructor.ConstructorError(
                None,
                None,
                "YAML aliases are not allowed",
                event.start_mark,  # type: ignore[arg-type]
            )
        return super().compose_node(parent, index)

    def construct_mapping(self, node: Any, deep: bool = False) -> dict[Any, Any]:
        seen: set[object] = set()
        for key_node, _ in node.value:
            key = key_node.value
            if key in seen:
                raise yaml.constructor.ConstructorError(
                    None, None, f"the field {key!r} is there twice", key_node.start_mark
                )
            seen.add(key)
        return super().construct_mapping(node, deep)


# An older format goes here with the function that turns it into the next one.
_UPGRADES: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {}


def _upgrade(data: dict[str, Any]) -> dict[str, Any]:
    schema = data.get("schema")
    while schema != RUN_SCHEMA:
        if schema is None:
            raise RunFileError([FieldProblem("schema", f"is missing. It should be {RUN_SCHEMA}")])
        upgrade = _UPGRADES.get(schema) if isinstance(schema, str) else None
        if upgrade is None:
            raise RunFileError(
                [
                    FieldProblem(
                        "schema", f"{str(schema)[:60]!r} is not known here, only {RUN_SCHEMA}"
                    )
                ],
                code="training.run_file_version",
                next_step=(
                    "If the file comes from a newer version of the app, update this one. "
                    "Otherwise make the same choices on the launch screen."
                ),
            )
        data = upgrade(data)
        schema = data.get("schema")
    return data


def parse_run_spec(data: object) -> RunSpec:
    """Check the choices, from a file, the screen or the API. Raises `RunFileError`."""
    if not isinstance(data, dict):
        raise RunFileError([FieldProblem("", "It must be a list of fields with values")])
    try:
        return RunSpec.model_validate(_upgrade(data))
    except ValidationError as error:
        problems = field_problems(error)
        if data.get("distillation") and any(".dataset" in p.field for p in problems):
            raise RunFileError(
                problems,
                code="training.run_file_waits_for_a_teacher",
                next_step="This file waits for the answers of a teacher. Open it under "
                "Distillation, Start from a run file.",
            ) from None
        raise RunFileError(problems) from None


def field_problems(error: ValidationError) -> list[FieldProblem]:
    """Plain words for each error. The wrong value is left out: it could be a secret."""
    problems = []
    errors = error.errors(include_input=False, include_url=False)
    places = [item["loc"] for item in errors]
    for item in errors:
        here = item["loc"]
        if any(len(p) > len(here) and p[: len(here)] == here for p in places):
            continue  # The exact place is named too, so the outer message only confuses.
        field = ""
        for part in item["loc"]:
            if isinstance(part, int):
                field += f"[{part}]"
            elif part not in ("literal['all-linear']", "tuple[Text, ...]"):
                field += f".{part}" if field else part
        kind = item["type"]
        if kind == "extra_forbidden":
            text = "is not a known field"
        elif kind == "missing":
            text = "is missing"
        else:
            text = item["msg"].removeprefix("Value error, ")
            text = text[0].lower() + text[1:] if text else "is wrong"
        problems.append(FieldProblem(field, text))
    return problems


def load_run_file(source: str | bytes | Path) -> RunSpec:
    """Read a run file. Raises `RunFileError` with the name of each wrong field."""
    raw = source.read_bytes() if isinstance(source, Path) else source
    if isinstance(raw, bytes):
        if len(raw) > MAX_RUN_FILE_BYTES:
            raise RunFileError([FieldProblem("", "The file is far too large for a run file")])
        try:
            raw = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise RunFileError([FieldProblem("", "The file is not UTF-8 text")]) from None
    # Comments never reach the model, so look for secrets in the text itself first.
    for number, line in enumerate(raw.splitlines(), start=1):
        if _SECRETS.search(line):
            raise RunFileError(
                [FieldProblem(f"line {number}", "looks like a password or a key")],
                code="training.run_file_secret",
                next_step=(
                    "Remove it from the file. If it is a real key, replace it at its provider, "
                    "because this file may have been copied."
                ),
            )
    try:
        data = yaml.load(raw, Loader=_RunFileLoader)  # noqa: S506  (a safe loader)
    except (yaml.YAMLError, ValueError, RecursionError) as error:
        mark = getattr(error, "problem_mark", None)
        where = f"line {mark.line + 1}" if mark is not None else ""
        what = getattr(error, "problem", None) or "The file is not valid YAML"
        raise RunFileError([FieldProblem(where, str(what))]) from None
    return parse_run_spec(data)


def dump_run_file(spec: RunSpec) -> str:
    """The one way to write a run file. Every field is written, with its value of today, so
    that a later change of a default does not change an old run."""
    data = spec.model_dump(mode="json", by_alias=True)
    # Newer fields are left out when they are empty, so that older files keep their digest.
    if data["script"] is None:
        del data["script"]
    for stage in data["stages"]:
        for name in ("grader", "reinforcement", "tools"):
            if stage[name] is None:
                del stage[name]
    return yaml.safe_dump(
        data,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
        width=1000,
    )


def run_file_schema() -> dict[str, Any]:
    """JSON Schema for editors and for the TypeScript client."""
    schema = RunSpec.model_json_schema(by_alias=True)
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "$id": RUN_SCHEMA, **schema}


# --------------------------------------------------------------------------------------
# 2. The run folder
# --------------------------------------------------------------------------------------


class RunFolder:
    """The files of one run. The same layout is used here and on a GPU server.

    run.yaml        the choices                                    written by the engine
    inputs.json     which rows to read, with their digests          written by the engine
    data/           the rows, as JSON lines                         written by the engine
    control.json    pause or cancel                                 written by the engine
    events.jsonl    what happens, one line each                     written by the worker
    record.json     what happened, for TRN-9                        written by the worker
    checkpoints/    to resume from                                  written by the worker
    adapter/        the result of each stage, as stage-0, stage-1   written by the worker

    With reinforcement tuning (TRN-13):
    rewards/        answers that wait for grades, and the grades    worker asks, engine grades
    samples.jsonl   some answers of each step, with their grades    written by the worker

    With a custom script (TRN-16):
    script/         the unpacked package, read only                 written by the engine
    script_env/     its wheels, unpacked                            written by the worker
    script_work/    the only folder that the script may write       written by the script
    """

    def __init__(self, path: Path) -> None:
        self.path = path

    @property
    def run_file(self) -> Path:
        return self.path / "run.yaml"

    @property
    def inputs(self) -> Path:
        return self.path / "inputs.json"

    @property
    def data(self) -> Path:
        return self.path / "data"

    @property
    def control(self) -> Path:
        return self.path / "control.json"

    @property
    def events(self) -> Path:
        return self.path / "events.jsonl"

    @property
    def record(self) -> Path:
        return self.path / "record.json"

    @property
    def checkpoints(self) -> Path:
        return self.path / "checkpoints"

    @property
    def adapter(self) -> Path:
        return self.path / "adapter"

    @property
    def rewards(self) -> Path:
        """Reinforcement tuning: the answers that wait for grades, and the grades."""
        return self.path / REWARDS_FOLDER

    @property
    def samples(self) -> Path:
        """Reinforcement tuning: some answers of each step, with their grades. In the folder of
        the rewards, because they hold text of the customer's rows and are locked with it."""
        return self.rewards / SAMPLES_FILE

    def resolve(self, relative: str) -> Path:
        """A path from an event or a record, inside this folder."""
        return self.path / _relative(relative)


class RowsFile(_Report):
    path: RelativePath
    sha256: Digest
    """Of the file as it is on disk. The worker checks it before it reads a row."""
    rows: Annotated[int, Field(ge=0)]


class ToolsFile(_Report):
    """The simulated tools of a stage, as `nx.tools/v1`."""

    path: RelativePath
    sha256: Digest
    """Of the file as it is on disk. The worker checks it before it reads a tool."""
    tools: Annotated[int, Field(ge=1)]
    answers: Annotated[int, Field(ge=0)]


class StageInputs(_Report):
    train: RowsFile
    validation: RowsFile | None = None
    tools: ToolsFile | None = None
    teacher_adapter: RelativePath | None = None
    """The folder with the adapter that `teacher.adapter` names."""


class Parent(_Report):
    """Where a forked run comes from."""

    run_id: str
    checkpoint_step: int
    changes: Mapping[str, tuple[Any, Any]] = Field(default_factory=dict)
    """Field name to its old and its new value, such as `stages[0].settings.epochs`."""


class RunInputs(_Report):
    """What the engine prepared for the worker. It holds nothing that somebody chose."""

    schema_: Literal["nx.run-inputs/v1"] = Field(default="nx.run-inputs/v1", alias="schema")
    run_id: str
    run_file_digest: Digest
    stages: tuple[StageInputs, ...]
    start_adapter: RelativePath | None = None
    """The folder with the adapter that `start_from` names."""
    start_checkpoint: RelativePath | None = None
    """For a fork: the checkpoint folder to begin with, a copy of the one of the parent. It is
    where the worker looks for its own checkpoints, so it goes on from there."""
    parent: Parent | None = None
    code_version: str = "unknown"
    """The version of the app, with its git commit where that is known."""
    container_digest: Digest | None = None
    base_weights_digest: Digest | None = None
    """`registry.weights_digest` of the model files, from the catalogue."""
    max_seconds: Annotated[float, Field(gt=0)] | None = None
    """The most working time of this run, over all its processes. The worker ends by itself
    before it is up, also when no engine is there to stop it."""
    sample: bool = False
    """True when the rows are made up."""

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)


class ControlCommand(StrEnum):
    PAUSE = "pause"
    CANCEL = "cancel"


def write_control(folder: RunFolder, command: ControlCommand) -> None:
    write_atomic(folder.control, json.dumps({"schema": CONTROL_SCHEMA, "command": command.value}))


def read_control(folder: RunFolder) -> ControlCommand | None:
    """What the worker should do now. A damaged or unknown command counts as none."""
    try:
        return ControlCommand(json.loads(folder.control.read_bytes())["command"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def clear_control(folder: RunFolder) -> None:
    """The engine calls this before it starts the worker again."""
    folder.control.unlink(missing_ok=True)


def write_atomic(path: Path, text: str) -> None:
    """Write a whole file or nothing, so that a reader never sees half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def file_digest(path: Path) -> str:
    with path.open("rb") as file:
        return "sha256:" + hashlib.file_digest(file, "sha256").hexdigest()


# --------------------------------------------------------------------------------------
# 3. Events
# --------------------------------------------------------------------------------------


class ExitCode(IntEnum):
    """How a worker ends. Anything else is a crash, and then there is no `end` event."""

    SUCCEEDED = 0
    PAUSED = 10
    CANCELLED = 11
    FAILED = 20


class EndState(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    PAUSED = "paused"


class PhaseName(StrEnum):
    CHECKING = "checking"
    LOADING_MODEL = "loading_model"
    READING_ROWS = "reading_rows"
    TRAINING = "training"
    SAVING = "saving"


class CheckpointReason(StrEnum):
    SCHEDULE = "schedule"
    BEST = "best"
    PAUSE = "pause"
    CANCEL = "cancel"
    END = "end"


class _Event(_Report):
    seq: Annotated[int, Field(ge=1)]
    """Goes up by one with each event of a run, also after a resume."""
    at: datetime
    """UTC, from the computer that trains. Its clock can be wrong, so never use it for a
    duration. `elapsed_s` is there for that."""
    elapsed_s: Annotated[float, Field(ge=0)]
    """Working time so far. Time while paused does not count."""
    sample: bool = False
    """True when the values are made up. A screen must say so."""


class DeviceInfo(_Report):
    kind: Literal["nvidia", "apple", "cpu"]
    name: str
    memory_bytes: int | None = None
    driver: str | None = None


class Environment(_Report):
    """What a run needs to be repeated, beside the run file."""

    code_version: str
    python: str
    system: str
    packages: Mapping[str, str]
    container_digest: Digest | None = None
    devices: tuple[DeviceInfo, ...]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def packages_digest(self) -> str:
        """One value for all package versions. It stands in for the container digest when a
        run has no container, as on a desktop."""
        lines = "".join(f"{name}=={self.packages[name]}\n" for name in sorted(self.packages))
        return "sha256:" + hashlib.sha256(lines.encode()).hexdigest()


class StartEvent(_Event):
    """The first event of each worker process, so there is one more after each resume."""

    type: Literal["start"] = "start"
    schema_: Literal["nx.run-events/v1"] = Field(default="nx.run-events/v1", alias="schema")
    run_id: str
    worker: str
    """Name and version, such as `nx_trainer 0.1.0`."""
    devices: tuple[DeviceInfo, ...]
    weights_bits: int
    compute: ComputeFormat
    """The format really used. Never `auto`."""
    resumed_from_step: int | None = None
    environment: Environment | None = None
    """What the run needs to be repeated. None from a worker that is older than this field."""

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)


class PhaseEvent(_Event):
    type: Literal["phase"] = "phase"
    phase: PhaseName
    stage: int | None = None
    """Counted from 0, as in `stages` of the run file."""


class DroppedRow(_Report):
    row_id: str
    reason: str


class RowsEvent(_Event):
    """What this tokenizer makes of the rows. It comes before the first step."""

    type: Literal["rows"] = "rows"
    stage: int
    train_rows: int
    validation_rows: int
    cut_rows: int
    """Rows longer than `max_length`. They train without their last tokens."""
    dropped_rows: int
    """Rows with nothing left to learn from, for example because the answer was cut off."""
    dropped: tuple[DroppedRow, ...] = ()
    """The first 50 of them."""
    longest_tokens: int
    total_tokens: int
    answer_tokens: int
    """Only these count in the loss."""
    total_steps: int


class GpuUse(_Report):
    index: int
    use_percent: float | None = None
    """None when the system does not report it."""
    memory_used_bytes: int | None = None


class StepEvent(_Event):
    type: Literal["step"] = "step"
    stage: int
    step: Annotated[int, Field(ge=1)]
    """Counted from 1 in each stage. After a crash some steps come twice. The later one
    counts."""
    total_steps: int
    epoch: float
    loss: float | None
    """None when it is not a number. Then `not_finite` names it."""
    learning_rate: float
    grad_norm: float | None = None
    margin: float | None = None
    """Preference tuning only: reward of the chosen answer minus that of the rejected one."""
    reward_chosen: float | None = None
    reward_rejected: float | None = None
    same_token_share: float | None = None
    """On-policy distillation only: the share of the words, from 0 to 1, at which the model and its
    teacher find the same next word the most likely."""
    repeats: float | None = None
    """On-policy distillation only: the share of the answers of this step that ended in a loop."""
    teacher_seconds: float | None = None
    """On-policy distillation only: the time that the teacher has used so far in this run. It is
    part of the working time."""
    not_finite: tuple[str, ...] = ()
    """Names of values that were infinite or not a number. JSON cannot hold those."""
    tokens: int
    """All tokens so far in this run, with padding left out."""
    tokens_per_second: float | None = None
    gpus: tuple[GpuUse, ...] = ()
    time_left_s: float | None = None
    """For the whole run. None until there are enough steps to say."""


class ValidationEvent(_Event):
    type: Literal["validation"] = "validation"
    stage: int
    step: int
    loss: float | None
    margin: float | None = None
    same_token_share: float | None = None
    repeats: float | None = None
    """Both as in `StepEvent`, over all validation rows."""
    not_finite: tuple[str, ...] = ()
    best: bool
    """True when this is the lowest loss of the stage so far."""
    checks_without_improvement: int = 0


class MemoryEvent(_Event):
    """Measured memory of one device. The parts add up to `total_bytes`."""

    type: Literal["memory"] = "memory"
    stage: int
    step: int
    device: int
    weights_bytes: int
    adapter_bytes: int
    gradients_bytes: int
    optimizer_bytes: int
    activations_bytes: int
    """The highest use in a step, minus the other parts."""
    cache_bytes: int
    """Reserved by the training software and free for the next step."""
    other_bytes: int = 0
    """Used by the driver or by other programs on the same device."""
    teacher_bytes: int = 0
    """The weights of the teacher, for on-policy distillation."""
    total_bytes: int
    limit_bytes: int | None
    """What the device has. None when the system does not report it."""

    @model_validator(mode="after")
    def _parts_add_up(self) -> Self:
        parts = (
            self.weights_bytes
            + self.adapter_bytes
            + self.gradients_bytes
            + self.optimizer_bytes
            + self.activations_bytes
            + self.cache_bytes
            + self.other_bytes
            + self.teacher_bytes
        )
        if parts != self.total_bytes:
            raise ValueError(f"the parts add up to {parts}, but total_bytes is {self.total_bytes}")
        return self


class CheckpointEvent(_Event):
    type: Literal["checkpoint"] = "checkpoint"
    stage: int
    step: int
    path: RelativePath
    bytes: int
    reason: CheckpointReason
    best: bool = False


class WarningEvent(_Event):
    """Something the user should know. The run goes on."""

    type: Literal["warning"] = "warning"
    code: str
    message: str
    next_step: str | None = None
    stage: int | None = None
    step: int | None = None


class StageOutcome(_Report):
    """How one stage ended, and which of its checkpoints is the result."""

    stage: int
    code: str
    """`finished`, `stopped_early`, `answers_repeat` or `time_limit`."""
    message: str
    steps: int
    """The last step that was trained."""
    best_step: int | None = None
    """The step with the lowest validation loss. None when nothing was checked."""
    result_step: int
    """The step whose checkpoint is the result. This is `best_step` when there is one, and else
    the last step."""


class StageEndEvent(StageOutcome, _Event):
    """A stage has its result. The next one starts, or the run ends."""

    type: Literal["stage_end"] = "stage_end"


class EndEvent(_Event):
    """The last event of each worker process. If it is missing, the worker crashed."""

    type: Literal["end"] = "end"
    state: EndState
    code: str
    """A stable name for the reason, such as `finished`, `stopped_early`, `time_limit` or
    `out_of_memory`."""
    message: str
    next_step: str | None = None
    stage: int | None = None
    step: int | None = None
    best_step: int | None = None
    adapter: RelativePath | None = None
    """The folder with the result, when there is one that can be used."""


class RewardEvent(_Event):
    """Reinforcement tuning: what the answers of one step got (TRN-13). Every 0 to 1 is a share
    of the answers."""

    type: Literal["reward"] = "reward"
    stage: int
    step: Annotated[int, Field(ge=1)]
    reward: float | None
    """The mean reward: the share of answers that passed, after the limits below."""
    reward_spread: float | None = None
    """Its standard deviation within the groups of answers to one question."""
    answer_tokens: float
    """The mean length of an answer, in tokens."""
    longest_answer: int
    cut: float
    """Reached `max_answer_tokens` and were cut. They do not count in the loss."""
    repeats: float
    """Repeat themselves. They get no reward, whatever the graders say."""
    undecided: float
    """The graders could not decide. They get no reward."""
    tool_calls: float | None = None
    """Tool-using agents: the mean number of tool calls in one conversation."""
    tool_errors: float | None = None
    """The share of tool calls that the simulator answered with an error: a tool that does not
    exist, or wrong values."""
    unfinished: float | None = None
    """Conversations that still called a tool after `max_turns`. They get no reward."""


class GraderCheckEvent(_Event):
    """Reinforcement tuning: one check on validation questions. A reward that rises while the
    test score falls means that the model learns a trick of the graders."""

    type: Literal["grader_check"] = "grader_check"
    stage: int
    step: int
    test_score: float | None
    """The share of validation questions whose answer passed. None without a decided grade."""
    reward: float | None
    """The mean reward since the check before."""
    falls: int
    """Checks in a row in which the reward rose and the test score fell."""
    unseen_tool_answers: int | None = None
    """Tool-using agents: tool answers of this check that never came in training."""


Event = (
    StartEvent
    | PhaseEvent
    | RowsEvent
    | StepEvent
    | ValidationEvent
    | MemoryEvent
    | CheckpointEvent
    | WarningEvent
    | StageEndEvent
    | EndEvent
    | RewardEvent
    | GraderCheckEvent
)

_EVENT: TypeAdapter[Event] = TypeAdapter(Annotated[Event, Field(discriminator="type")])


def parse_event(line: str | bytes) -> Event | None:
    """One line of `events.jsonl`. None when it is damaged, or of a type not known here."""
    try:
        return _EVENT.validate_json(line)
    except ValidationError:
        return None


class EventReader:
    """Reads `events.jsonl` while a worker is still writing it.

    Call `read()` again and again: each call gives only the new events. A last line without
    an end is left alone until the rest of it arrives. A line that stays broken, because the
    worker crashed in the middle of it, is skipped and counted in `skipped`.
    """

    def __init__(self, path: Path, *, offset: int = 0) -> None:
        self.path = path
        self.offset = offset
        """Bytes read so far. Keep it to go on after a restart."""
        self.skipped = 0

    def read(self) -> list[Event]:
        try:
            with self.path.open("rb") as file:
                file.seek(self.offset)
                data = file.read()
        except FileNotFoundError:
            return []
        complete = data[: data.rfind(b"\n") + 1]
        self.offset += len(complete)
        events = []
        for line in complete.splitlines():
            if not line.strip():
                continue
            event = parse_event(line)
            if event is None:
                self.skipped += 1
            else:
                events.append(event)
        return events


class EventWriter:
    """Used by the workers. Adds events to `events.jsonl`, also after a crash or a resume.
    More than one thread can write."""

    def __init__(
        self,
        path: Path,
        *,
        clock: Callable[[], float],
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        elapsed_before: float = 0.0,
        sample: bool = False,
    ) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._clock = clock
        self._now = now
        self._sample = sample
        self._elapsed_before = elapsed_before
        self._waiting: list[str] = []
        self._lock = threading.Lock()
        self._file = path.open("ab", buffering=0)
        data = path.read_bytes()
        if data and not data.endswith(b"\n"):
            # End the half line of a crashed worker, so that it spoils only itself.
            self._file.write(b"\n")
        self._seq = max((event.seq for event in EventReader(path).read()), default=0)
        self._started = clock()

    def mark_sample(self, sample: bool) -> None:
        """Label the events from now on, when the rows turn out to be made up."""
        self._sample = sample

    @property
    def elapsed_s(self) -> float:
        return self._elapsed_before + self._clock() - self._started

    def write(self, event_class: type[_Event], **values: Any) -> _Event:
        with self._lock:
            self._seq += 1
            event = event_class(
                seq=self._seq,
                at=self._now(),
                elapsed_s=round(self.elapsed_s, 3),
                sample=self._sample,
                **values,
            )
            self._waiting.append(event.model_dump_json(by_alias=True) + "\n")
            self._flush()
            return event

    def _flush(self) -> None:
        """A full disk must not end a run that could still save itself. The lines wait."""
        while self._waiting:
            line = self._waiting[0].encode()
            try:
                written = self._file.write(line)
            except OSError as error:
                if error.errno != errno.ENOSPC:
                    raise
                return
            if written < len(line):
                # Half a line is on disk. End it later and write the whole line again.
                self._waiting[0] = "\n" + self._waiting[0].lstrip("\n")
                return
            self._waiting.pop(0)

    def close(self) -> None:
        self._flush()
        self._file.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.close()


def finite(**values: float | None) -> tuple[dict[str, float | None], tuple[str, ...]]:
    """Split measured values into those that JSON can hold and the names of those it cannot."""
    clean = {k: v if v is None or math.isfinite(v) else None for k, v in values.items()}
    return clean, tuple(k for k, v in values.items() if v is not None and not math.isfinite(v))


# --------------------------------------------------------------------------------------
# 4. Checkpoints
# --------------------------------------------------------------------------------------

CHECKPOINT_FILE = "nx_checkpoint.json"
"""Written last into each checkpoint folder. A folder without it is not complete."""


class CheckpointState(_Report):
    """What a checkpoint says about itself, beside the files of the training software."""

    schema_: Literal["nx.checkpoint/v1"] = Field(default="nx.checkpoint/v1", alias="schema")
    run_id: str
    """The run that wrote it. A fork begins with a copy of a checkpoint of its parent."""
    run_file_digest: Digest
    base_model: BaseModelRef
    weights_bits: int
    adapter: Mapping[str, Any]
    """The `adapter` part of the run file."""
    parameters: int = 0
    """Of the base model."""
    stage: int
    step: int
    tokens: int
    forward_tokens: int
    """Tokens that were only read and not learned from, in validation and by a reference."""
    tracker: Mapping[str, float | int | None]
    """The best step so far, and how many checks were not better."""
    environment: Environment
    files: Mapping[str, Digest]
    """Every other file of the folder with its digest."""

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)


class CheckpointVersionError(TrainingError):
    """The checkpoint is good, but another version of the app wrote it."""

    code = "training.checkpoint_of_another_version"
    next_step = "Update the app, or start this run again from its first step."


def seal_checkpoint(folder: Path, **state: Any) -> CheckpointState:
    """Say that the folder is complete. Call it when every other file is there."""
    files = {
        path.relative_to(folder).as_posix(): file_digest(path)
        for path in sorted(folder.rglob("*"))
        if path.is_file() and path.name != CHECKPOINT_FILE
    }
    new = CheckpointState(files=files, **state)
    write_atomic(folder / CHECKPOINT_FILE, new.model_dump_json(by_alias=True, indent=2) + "\n")
    return new


def read_checkpoint(folder: Path) -> CheckpointState | None:
    """Compares every file with its digest. None when something is missing or was damaged.
    Raises `CheckpointVersionError`."""
    try:
        data = json.loads((folder / CHECKPOINT_FILE).read_bytes())
        written_as = data["schema"]
        if written_as != "nx.checkpoint/v1":
            raise CheckpointVersionError(
                f"{folder.name} was written by another version of the app, as {written_as}, "
                "and this version cannot read it."
            )
        state = CheckpointState.model_validate(data)
        for name, digest in state.files.items():
            if file_digest(folder / name) != digest:
                return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return state


# --------------------------------------------------------------------------------------
# 5. The run record
# --------------------------------------------------------------------------------------


class Difference(_Report):
    name: str
    then: str
    now: str


def compare_environments(then: Environment, now: Environment) -> tuple[Difference, ...]:
    """Everything that could make a repeated run give other numbers. Empty means none known."""

    def flat(environment: Environment) -> dict[str, str]:
        values = {
            "app version": environment.code_version,
            "Python": environment.python,
            "operating system": environment.system,
            "container": environment.container_digest or "none",
        }
        for name, version in environment.packages.items():
            values[f"package {name}"] = version
        for number, device in enumerate(environment.devices):
            driver = f", driver {device.driver}" if device.driver else ""
            values[f"device {number}"] = f"{device.name}{driver}"
        return values

    old, new = flat(then), flat(now)
    names = [*old, *(name for name in new if name not in old)]
    return tuple(
        Difference(name=name, then=old.get(name, "none"), now=new.get(name, "none"))
        for name in names
        if old.get(name) != new.get(name)
    )


class AdapterFormat(StrEnum):
    PEFT = "peft"
    MLX = "mlx"
    """Works only with MLX on Apple Silicon. Other servers need a conversion first."""
    MODEL = "model"
    """A whole model, after full tuning: `model.safetensors`, its settings and its tokenizer."""
    MLX_MODEL = "mlx_model"
    """The same, written by MLX."""

    @property
    def is_whole_model(self) -> bool:
        return self in (AdapterFormat.MODEL, AdapterFormat.MLX_MODEL)


TOKENIZER_FILES = (
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
    "added_tokens.json",
    "chat_template.jinja",
    "vocab.json",
    "merges.txt",
    "tokenizer.model",
)
"""The files of a tokenizer that a model folder can have. A whole model has them beside it."""

WHOLE_MODEL_FILES = ("model.safetensors", "config.json", "generation_config.json", *TOKENIZER_FILES)
"""What the result of full tuning holds."""


class AdapterResult(_Report):
    path: RelativePath
    digest: Digest
    """Of the safetensors file."""
    format: AdapterFormat
    base_model: BaseModelRef
    weights_bits: int
    stage: int
    step: int
    """The step whose values these are. With early stopping that is the best one."""
    started_from: Digest | None = None
    """The adapter that its stage began with: that of the stage before, or the one that
    `start_from` names. None for a new adapter."""


class ComputeEstimate(_Report):
    """An estimate, not a measurement."""

    flops: int
    method: str
    """The formula in words, with its inputs."""


class RunRecord(_Report):
    """What happened. The worker writes it at each end, also after a failure."""

    schema_: Literal["nx.run-record/v1"] = Field(default="nx.run-record/v1", alias="schema")
    run_id: str
    run_file_digest: Digest
    parent: Parent | None = None
    start_from: StartFrom | None = None
    """The adapter of an earlier run that this one went on from."""
    seed: int
    base_model: BaseModelRef
    base_weights_digest: Digest | None = None
    datasets: tuple[DatasetRef, ...]
    weights_bits: int
    compute: ComputeFormat
    environment: Environment
    """Of the last worker process. If it changed during the run, `environment_changes` says
    how."""
    environment_changes: tuple[Difference, ...] = ()
    started_at: datetime
    ended_at: datetime
    working_seconds: float
    gpu_hours: float
    """Working time multiplied by the number of GPUs. Zero for a run on the processor."""
    teacher_seconds: float | None = None
    """The part of the working time in which a teacher read the answers of the model. None for a
    run without a teacher."""
    teachers: tuple[BaseModelRef, ...] = ()
    tokens: int
    compute_estimate: ComputeEstimate | None
    state: EndState
    code: str
    message: str
    steps: int
    best_step: int | None = None
    stages: tuple[StageOutcome, ...] = ()
    """The stages that have a result, each with the reason why it ended."""
    adapter: AdapterResult | None = None
    sample: bool = False
    custom: bool = False
    """A custom training script trained it (TRN-16), not the worker's own loop."""

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)


def read_record(folder: RunFolder) -> RunRecord | None:
    try:
        return RunRecord.model_validate_json(folder.record.read_bytes())
    except (OSError, ValidationError):
        return None


# --------------------------------------------------------------------------------------
# What the module does for others
# --------------------------------------------------------------------------------------


class RunState(StrEnum):
    """The job states of docs/architecture.md."""

    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Run(_Report):
    id: str
    project_id: str
    line_id: str
    spec: RunSpec
    state: RunState
    reason: str | None = None
    """Always there for a failed run, in words that a user can act on."""
    next_step: str | None = None
    parent_run_id: str | None = None
    """The run this one was forked from."""
    repeats_run_id: str | None = None
    """The run whose file this one used again."""
    launch_id: str | None = None
    """Runs that were started together, on the same data, have the same one."""
    created_at: datetime
    ended_at: datetime | None = None
    sample: bool = False
    estimate_id: str | None = None
    verdict_id: str | None = None
    """Of the fit check that allowed the start (`StartDecision` of `fit`). The spend of the run
    is shown against that estimate, also after a newer one was saved (VIS-8)."""


class ResultFile(_Report):
    """One file of the result of a run."""

    name: str
    digest: Digest
    size_bytes: int


RUN_FINISHED = "training.run.finished"
"""The topic when a run ends, with `run_id`, `line_id`, `project_id` and `state`. It can come
more than once for one run."""


@runtime_checkable
class Training(Protocol):
    """The calls other modules make."""

    def launch(
        self,
        run_spec: RunSpec,
        *,
        project_id: str,
        line_id: str,
        override_reason: str | None = None,
    ) -> Run:
        """Start a run, or put it in the queue. Raises `TrainingError` when it may not start.
        `override_reason` starts it although the estimate says that it may not fit, and the
        activity log names it."""
        ...

    def check(self, run_spec: RunSpec, *, project_id: str, line_id: str) -> Sequence[TrainingError]:
        """Everything that `launch` would refuse now, besides the dataset, so that a plan can
        say it before there is one. Nothing is started, held or noted. A start that may not fit
        in memory is one of them, with the code `compute.does_not_fit`: `override_reason` lets
        `launch` start it anyway."""
        ...

    def get_run(self, run_id: str) -> Run:
        """Raises `RunNotFoundError`."""
        ...

    def list_runs(self, line_id: str) -> Sequence[Run]:
        """The newest first."""
        ...

    def events(self, run_id: str, *, after_seq: int = 0) -> Sequence[Event]:
        """The events after the one you saw last."""
        ...

    def record(self, run_id: str) -> RunRecord | None:
        """None until the worker has ended for the first time."""
        ...

    def result_files(self, run_id: str) -> Sequence[ResultFile]:
        """The adapter, its settings and the run file. For a run that failed or was cancelled,
        those of its best checkpoint. Empty when nothing can be used."""
        ...

    def base_weights_digest(self, run_id: str) -> str | None:
        """`registry.weights_digest` of the base model that the run loaded."""
        ...

    def pause(self, run_id: str) -> Run: ...

    def resume(self, run_id: str) -> Run: ...

    def cancel(self, run_id: str) -> Run: ...


# --------------------------------------------------------------------------------------
# 7. Custom training scripts (TRN-16)
# --------------------------------------------------------------------------------------

SCRIPT_SCHEMA = "nx.script/v1"
SCRIPT_MANIFEST = "nx_script.toml"
"""At the top of the package. It names the script, its entry point and its dependencies."""
SCRIPT_FOLDER = "script"
"""In the run folder: the unpacked package, which the worker only reads."""
SCRIPT_WORK = "script_work"
"""In the run folder: the only folder that the script may write."""
MAX_SCRIPT_FILES = 2000
MAX_SCRIPT_BYTES = 8 * 1024**3
"""Unpacked. Dependencies come as wheels in the package, because the script has no network."""
_WHEEL = re.compile(
    r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._]*)-(?P<version>[^-]+)(-[^-]+)?-[^-]+-[^-]+-[^-]+\.whl$"
)


def package_name(name: str) -> str:
    """As PyPI compares names (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).lower()


class ScriptError(TrainingError):
    """The package of a custom script cannot be used."""

    code = "training.script_invalid"
    status = 422
    next_step = "Correct the package, then add it again."


class ScriptWheel(_Report):
    """One dependency, as a wheel inside the package."""

    name: Text
    version: Text
    file: RelativePath
    sha256: Digest

    model_config = ConfigDict(extra="forbid", frozen=True)


class ScriptManifest(_Report):
    """`nx_script.toml`. Example:

    ```toml
    schema = "nx.script/v1"
    name = "Sample trainer"
    entry = "train.py"
    gpus = 1
    silence_minutes = 15

    [[wheels]]
    name = "einops"
    version = "0.8.1"
    file = "wheels/einops-0.8.1-py3-none-any.whl"
    sha256 = "sha256:..."
    ```

    The script runs with the Python and the libraries of the worker (PyTorch, Transformers,
    PEFT, safetensors), and the wheels on top of them."""

    schema_: Literal["nx.script/v1"] = Field(default="nx.script/v1", alias="schema")
    name: Text
    entry: RelativePath
    """A Python file in the package. It runs as `__main__`."""
    gpus: Annotated[StrictInt, Field(ge=1, le=8)] = 1
    silence_minutes: Annotated[StrictInt, Field(ge=1, le=240)] = 15
    """A script that reports nothing for this long is ended (proposed)."""
    wheels: Annotated[tuple[ScriptWheel, ...], Field(max_length=200)] = ()

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


def read_manifest(folder: Path) -> ScriptManifest:
    """Raises `ScriptError` with the name of each wrong field."""
    import tomllib

    path = folder / SCRIPT_MANIFEST
    if not path.is_file() or path.is_symlink():
        raise ScriptError(f"The package has no {SCRIPT_MANIFEST} at its top.")
    try:
        data = tomllib.loads(path.read_text("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ScriptError(f"{SCRIPT_MANIFEST} cannot be read: {str(error)[:200]}") from None
    if data.get("schema", SCRIPT_SCHEMA) != SCRIPT_SCHEMA:
        raise ScriptError(
            f"{SCRIPT_MANIFEST} was written for {str(data.get('schema'))[:40]}, and this version "
            f"of the app reads {SCRIPT_SCHEMA}.",
            next_step="Update the app, or write the package for this version.",
        )
    try:
        return ScriptManifest.model_validate(data)
    except ValidationError as error:
        said = "; ".join(str(problem) for problem in field_problems(error))
        raise ScriptError(f"{SCRIPT_MANIFEST} has wrong fields: {said}.") from None


def check_package(folder: Path) -> ScriptManifest:
    """Every file that the manifest names is there, unchanged, and nothing links outside."""
    manifest = read_manifest(folder)
    for path in folder.rglob("*"):
        if path.is_symlink():
            raise ScriptError(
                f"{path.relative_to(folder).as_posix()} is a link. A package holds files only."
            )
    entry = folder / manifest.entry
    if not manifest.entry.endswith(".py") or not entry.is_file():
        raise ScriptError(f"The entry point {manifest.entry} is not a Python file of the package.")
    seen = set()
    for wheel in manifest.wheels:
        name = package_name(wheel.name)
        if name in seen:
            raise ScriptError(f"{wheel.name} is named twice.")
        seen.add(name)
        found = _WHEEL.match(PurePosixPath(wheel.file).name)
        if found is None or not (folder / wheel.file).is_file():
            raise ScriptError(f"{wheel.file} is not a wheel in the package.")
        if (package_name(found["name"]), found["version"]) != (name, wheel.version):
            raise ScriptError(
                f"{wheel.file} is not {wheel.name} {wheel.version}, as {SCRIPT_MANIFEST} says."
            )
        if file_digest(folder / wheel.file) != wheel.sha256:
            raise ScriptError(f"{wheel.file} is not the file that {SCRIPT_MANIFEST} names.")
    return manifest


def package_digest(folder: Path) -> str:
    """One value for the whole unpacked package: every file by its path and its content. The
    worker compares it with `ScriptRef.digest` before it runs anything."""
    lines = []
    for path in sorted(folder.rglob("*")):
        if path.is_file() and not path.is_symlink():
            lines.append(f"{path.relative_to(folder).as_posix()}\t{file_digest(path)}\n")
    return "sha256:" + hashlib.sha256("".join(lines).encode()).hexdigest()


def unpack_package(archive: Path, target: Path) -> ScriptManifest:
    """Unpacks a package (a zip file) into the empty folder `target`, and checks it. A name
    outside the folder, a link, too many files or too many bytes are refused before anything
    is written."""
    import stat
    import zipfile

    try:
        package = zipfile.ZipFile(archive)
    except (zipfile.BadZipFile, OSError):
        raise ScriptError("The package is not a zip file.") from None
    with package:
        members = package.infolist()
        if len(members) > MAX_SCRIPT_FILES:
            raise ScriptError(f"The package has more than {MAX_SCRIPT_FILES} files.")
        if sum(member.file_size for member in members) > MAX_SCRIPT_BYTES:
            raise ScriptError(
                f"The package is larger than {MAX_SCRIPT_BYTES // 1024**3} GB unpacked."
            )
        for member in members:
            name = member.filename
            if _ABSOLUTE.match(name) or "\\" in name or ".." in name.split("/") or ":" in name:
                raise ScriptError(f"{name[:200]} would be written outside the package.")
            if stat.S_ISLNK(member.external_attr >> 16):
                raise ScriptError(f"{name[:200]} is a link. A package holds files only.")
        target.mkdir(parents=True, exist_ok=True)
        written = 0
        for member in members:
            path = target / member.filename
            if member.is_dir():
                path.mkdir(parents=True, exist_ok=True)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            with package.open(member) as source, path.open("wb") as out:
                while part := source.read(1024 * 1024):
                    written += len(part)
                    if written > MAX_SCRIPT_BYTES:  # the sizes in the zip can lie
                        raise ScriptError(
                            f"The package is larger than {MAX_SCRIPT_BYTES // 1024**3} GB unpacked."
                        )
                    out.write(part)
    return check_package(target)


# --------------------------------------------------------------------------------------
# 8. Grades for reinforcement tuning (TRN-13)
# --------------------------------------------------------------------------------------

REWARDS_SCHEMA = "nx.rewards/v1"
REWARDS_FOLDER = "rewards"
SAMPLES_FILE = "samples.jsonl"
MAX_ANSWERS_TO_GRADE = 4096
"""In one request."""


class GradePurpose(StrEnum):
    TRAIN = "train"
    """The answers of a step. Their grades become the reward."""
    CHECK = "check"
    """The answers to validation questions. Their grades become the test score."""


class AnswerToScore(_Report):
    question: str
    """The last message of the user."""
    answer: str
    reference: str
    """The answer of the dataset row."""


class GradeRequest(_Report):
    """Written by the worker as `rewards/ask-<number>.json`. The engine grades the answers with
    the graders of `evaluation` and writes `rewards/reply-<number>.json`."""

    schema_: Literal["nx.rewards/v1"] = Field(default="nx.rewards/v1", alias="schema")
    number: Annotated[int, Field(ge=1)]
    stage: int
    step: int
    purpose: GradePurpose
    answers: Annotated[tuple[AnswerToScore, ...], Field(min_length=1, max_length=4096)]


class Grade(_Report):
    passed: bool | None
    """None when the graders could not decide. It never counts as passed."""
    reason: str = ""


class GradeProblem(_Report):
    code: str
    message: str
    next_step: str | None = None


class GradeReply(_Report):
    schema_: Literal["nx.rewards/v1"] = Field(default="nx.rewards/v1", alias="schema")
    number: int
    grades: tuple[Grade, ...] = ()
    """One for each answer, in the same order."""
    problem: GradeProblem | None = None
    """Set when no answer could be graded, for example because a judge is not allowed for
    training. The worker stops with it."""


def grade_request_path(folder: RunFolder, number: int) -> Path:
    return folder.rewards / f"ask-{number:06d}.json"


def grade_reply_path(folder: RunFolder, number: int) -> Path:
    return folder.rewards / f"reply-{number:06d}.json"


def write_atomically(path: Path, text: str) -> None:
    """The reader never sees half a file: it is written beside, and then renamed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f".{path.name}.part")
    part.write_text(text, encoding="utf-8")
    os.replace(part, path)


class RewardSample(_Report):
    """One line of `samples.jsonl`."""

    stage: int
    step: int
    question: str
    answer: str
    reference: str
    passed: bool | None
    reason: str = ""
    tokens: int
    cut: bool = False
    repeats: bool = False
    purpose: GradePurpose = GradePurpose.TRAIN
    conversation: tuple[SampleMessage, ...] = ()
    """Tool-using agents: the whole conversation, with each tool call and its simulated answer.
    `answer` is then its last message."""
    unfinished: bool = False
    """It still called a tool after the last turn."""


class SampleCall(_Report):
    name: str
    arguments: str
    """As JSON text."""


class SampleMessage(_Report):
    role: str
    """system, user, assistant or tool."""
    content: str = ""
    name: str | None = None
    """The tool that answered."""
    tool_calls: tuple[SampleCall, ...] = ()
    simulated: ToolAnswerKind | None = None
    """Only for a tool answer: where the simulator took it from."""


# --------------------------------------------------------------------------------------
# 9. Simulated tools for tool-using agents (TRN-14)
# --------------------------------------------------------------------------------------

TOOLS_SCHEMA = "nx.tools/v1"
MAX_TOOLS = 64
MAX_TOOL_ANSWERS = 20_000
MAX_TOOL_SET_BYTES = 16 * 1024 * 1024
NO_ANSWER = "The simulator has no answer for these values."
SECRET_MARK = "[secret]"
_TOOL_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}")
_JSON_TYPES = frozenset({"string", "number", "integer", "boolean", "array", "object", "null"})
_SCHEMA_WORDS = frozenset(
    {"type", "description", "enum", "items", "properties", "required", "default", "title"}
)
_SECRET_KEY = re.compile(
    r"pass(word|wd)?$|secret|token|api[_-]?key|authori[sz]ation|credential|private[_-]?key|cookie",
    re.IGNORECASE,
)
"""Names of values that hold a secret whatever they look like, such as `password`."""


class ToolAnswerKind(StrEnum):
    """Where an answer of the simulator comes from."""

    RECORDED = "recorded"
    """A real tool gave it, in a conversation of the dataset."""
    MADE_UP = "made_up"
    """A person wrote it."""
    TEST_ONLY = "test_only"
    """Recorded, and given only in the test, so the model never saw it in training."""
    ERROR = "error"
    """The simulator refused the call: a tool that does not exist, wrong values, or no answer."""


class ToolAnswer(_Choices):
    """What a simulated tool answers for exactly these values."""

    when: Mapping[str, JsonValue] = Field(default_factory=dict)
    """The values of the call. Leave it empty for a tool without values."""
    result: JsonValue = None
    """The answer, as the real tool would give it."""
    error: Annotated[str, Field(min_length=1, max_length=2000)] | None = None
    """Or the error that the real tool would give."""
    test_only: StrictBool = False
    """Given only in the test, so that the model is tested on tool answers it has not seen."""
    made_up: StrictBool = True
    """Nobody recorded it: a person wrote it. Answers that the engine takes from recorded
    conversations say False."""

    @model_validator(mode="after")
    def _one_answer(self) -> Self:
        if self.error is not None and self.result is not None:
            raise ValueError("an answer has a result or an error, not both")
        return self

    @property
    def kind(self) -> ToolAnswerKind:
        if self.made_up:
            return ToolAnswerKind.MADE_UP
        return ToolAnswerKind.TEST_ONLY if self.test_only else ToolAnswerKind.RECORDED


def _parameters_problem(schema: Mapping[str, Any]) -> str | None:
    properties = schema.get("properties", {})
    if schema.get("type") != "object" or not isinstance(properties, Mapping):
        return "parameters must be a JSON schema of the type 'object' with properties"
    for key, one in properties.items():
        if not isinstance(one, Mapping):
            return f"the parameter '{key}' must be a JSON schema"
        if unknown := set(one) - _SCHEMA_WORDS:
            return (
                f"the parameter '{key}' uses {', '.join(sorted(unknown))}, which the simulator "
                f"does not check. It knows {', '.join(sorted(_SCHEMA_WORDS))}"
            )
        kinds = one.get("type", "string")
        for kind in kinds if isinstance(kinds, list) else [kinds]:
            if kind not in _JSON_TYPES:
                return f"the parameter '{key}' has the type '{kind}', which JSON does not have"
    required = schema.get("required", [])
    if not isinstance(required, list) or not set(required) <= set(properties):
        return "'required' must list names of its properties"
    return None


def _no_parameters() -> dict[str, JsonValue]:
    return {"type": "object", "properties": {}}


class SimulatedTool(_Choices):
    name: str
    description: Annotated[str, Field(min_length=1, max_length=4000)]
    parameters: Mapping[str, JsonValue] = Field(default_factory=lambda: _no_parameters())
    """A JSON schema of the type `object`, as chat templates take the values of a tool."""
    answers: tuple[ToolAnswer, ...] = ()
    otherwise: ToolAnswer | None = None
    """For values that have no answer above. Left out: the error `NO_ANSWER`."""

    @model_validator(mode="after")
    def _a_tool_that_can_be_simulated(self) -> Self:
        if not _TOOL_NAME.fullmatch(self.name):
            raise ValueError(
                f"the tool name '{self.name}' must start with a letter or '_' and hold at most 64 "
                "letters, digits, '_' and '-'"
            )
        if problem := _parameters_problem(self.parameters):
            raise ValueError(f"tool '{self.name}': {problem}")
        known = set(self.properties)
        for number, answer in enumerate(self.answers):
            if unknown := set(answer.when) - known:
                raise ValueError(
                    f"tool '{self.name}': answers[{number}] has values that the tool does not "
                    f"take: {', '.join(sorted(unknown))}"
                )
        return self

    @property
    def properties(self) -> Mapping[str, Mapping[str, Any]]:
        properties = self.parameters.get("properties", {})
        return (
            cast(Mapping[str, Mapping[str, Any]], properties)
            if isinstance(properties, Mapping)
            else {}
        )

    def for_template(self) -> dict[str, Any]:
        """As chat templates take a tool."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": dict(self.parameters),
            },
        }


class ToolSet(_Choices):
    """`nx.tools/v1`: tools with their descriptions and the answers of a simulator. It names no
    address and no command, so a run cannot reach a real tool."""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    schema_: Literal["nx.tools/v1"] = Field(default="nx.tools/v1", alias="schema")
    tools: Annotated[tuple[SimulatedTool, ...], Field(min_length=1, max_length=MAX_TOOLS)]

    @model_validator(mode="after")
    def _a_set_that_can_be_used(self) -> Self:
        names = [tool.name for tool in self.tools]
        if twice := sorted({name for name in names if names.count(name) > 1}):
            raise ValueError(f"each tool needs its own name: {', '.join(twice)}")
        if (total := self.answer_count) > MAX_TOOL_ANSWERS:
            raise ValueError(f"{total} answers are more than {MAX_TOOL_ANSWERS}")
        for field, text in _texts(self.model_dump(mode="json", by_alias=True)):
            if _SECRETS.search(text):
                raise ValueError(
                    f"{field} looks like a password or a key. Remove it: a model would learn it"
                )
        return self

    def text(self) -> str:
        """The canonical JSON: the same tools always give the same text and the same digest."""
        data = self.model_dump(mode="json", by_alias=True)
        return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    @property
    def digest(self) -> str:
        return "sha256:" + hashlib.sha256(self.text().encode("utf-8")).hexdigest()

    @property
    def answer_count(self) -> int:
        return sum(len(tool.answers) for tool in self.tools)


def read_tool_set(text: str) -> ToolSet:
    """Raises `ValueError` with a sentence for each mistake."""
    if len(text.encode("utf-8")) > MAX_TOOL_SET_BYTES:
        raise ValueError(f"A tool set holds at most {MAX_TOOL_SET_BYTES // 1024 // 1024} MB.")
    try:
        return ToolSet.model_validate_json(text)
    except ValidationError as error:
        raise ValueError(
            "; ".join(
                f"{'.'.join(str(part) for part in one['loc']) or 'the file'}: {one['msg']}"
                for one in error.errors()
            )
        ) from None


def hide_secrets(value: JsonValue) -> tuple[JsonValue, int]:
    """Recorded calls can hold keys and passwords. Each one becomes `[secret]` before a simulator
    or a model sees it. Returns the cleaned value and how many were replaced."""
    count = 0

    def clean(item: JsonValue, key: str = "") -> JsonValue:
        nonlocal count
        if isinstance(item, str):
            if item and _SECRET_KEY.search(key):
                count += 1
                return SECRET_MARK
            cleaned, found = _SECRETS.subn(SECRET_MARK, item)
            count += found
            return cleaned
        if isinstance(item, Mapping):
            return {name: clean(one, name) for name, one in item.items()}
        if isinstance(item, list):
            return [clean(one, key) for one in item]
        return item

    return clean(value), count
