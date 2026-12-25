"""Turns a run file, or a plain description, into one form that can be calculated with."""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from nx_engine.contracts import training
from nx_engine.contracts.catalogue import Catalogue, CatalogueError, ModelEntry
from nx_engine.contracts.compute import Method, ModelShape, Workload
from nx_engine.contracts.datasets import Datasets, DatasetsError
from nx_engine.modules.compute import memory, shapes
from nx_engine.modules.compute.estimates.texts import ROWS_READ, Lengths, RowLengths

SHORT_ANSWER = 0.25
"""How long an answer is at least, as a share of the longest one that is allowed (proposed)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class StageLoad:
    """One stage of a run."""

    work: Workload
    """Its `longest_tokens` is the longest row, and never more than the run cuts to."""
    lengths: Lengths | None = None
    epochs: float = 1.0
    max_steps: int | None = None
    has_reference: bool = True
    """Only for a method that compares: it starts from an adapter and keeps a copy of it."""
    learns: training.Method = training.Method.SFT
    trains: training.AdapterType = training.AdapterType.LORA
    answers: int = 1
    """How many answers the model writes to each question, with reinforcement."""
    longest_answer: int = 0
    """The model writes answers of up to this many tokens itself, and learns from them."""

    @property
    def written_rows(self) -> int:
        """The answers of a step, which TRL lets the model write at the same time."""
        work = self.work
        return work.batch_size * work.gradient_accumulation if self.longest_answer else 0

    @property
    def way(self) -> str:
        """How the run learns, in one word for the measurements. Its bits stand beside it."""
        known = (training.Method.SFT, training.Method.DPO, training.Method.CONTINUED_PRETRAINING)
        base = self.work.method.value if self.learns in known else self.learns.value
        ending = {training.AdapterType.DORA: "+dora", training.AdapterType.NONE: "+full"}
        return base + ending.get(self.trains, "")

    def tokens(self) -> tuple[int, int] | None:
        """All tokens that this stage trains on, low and high. None when nobody knows."""
        work = self.work
        if self.lengths is not None:
            rows = self.lengths.rows_at(work.longest_tokens)
            low, high = self.lengths.total(work.longest_tokens - self.longest_answer)
            if self.longest_answer:
                if self.learns is training.Method.GRPO:
                    low = high = 0  # The worker counts only what the model writes.
                written = rows * self.answers * self.longest_answer
                low, high = low + round(written * SHORT_ANSWER), high + written
        elif work.rows is not None and work.average_tokens is not None:
            rows = work.rows
            low = high = rows * work.average_tokens
        else:
            return None
        share = self.epochs
        if self.max_steps is not None:
            rows_in_a_step = max(work.batch_size * work.gradient_accumulation // self.answers, 1)
            steps = math.ceil(rows / rows_in_a_step) * self.epochs
            if steps:
                share *= min(1.0, self.max_steps / steps)
        return round(low * share), round(high * share)


@dataclass(frozen=True, slots=True, kw_only=True)
class Question:
    """What somebody wants to start."""

    shape: ModelShape
    stages: Sequence[StageLoad]
    """One after the other. The largest one decides the memory."""
    kind: training.TargetKind | None = None
    """None for a plain description, which fits any computer."""
    model_id: str | None = None
    model_is_here: bool | None = None
    download_bytes: int | None = None
    teacher_download_bytes: int = 0
    """The files of the teachers that are not on this computer yet."""
    checkpoints_kept: int = 2
    warnings: Sequence[str] = field(default_factory=tuple)

    @property
    def is_known(self) -> bool:
        return shapes.is_known(self.shape)

    @property
    def is_chat(self) -> bool:
        return self.stages[0].work.method is Method.CHAT

    @property
    def writes_with(self) -> training.Method | None:
        """The method in which the model writes its answers itself. That takes far longer for each
        token than reading, and beside a teacher it takes longer again."""
        return next((stage.learns for stage in self.stages if stage.longest_answer), None)


class Reader:
    """Asks the catalogue and the datasets for what the run file only names."""

    def __init__(
        self, catalogue: Callable[[], Catalogue], datasets: Callable[[], Datasets]
    ) -> None:
        self._catalogue = catalogue
        self._datasets = datasets
        self._lengths = RowLengths()

    def of_workload(self, work: Workload) -> Question:
        return Question(
            shape=work.model,
            stages=(StageLoad(work=work, epochs=work.epochs),),
            checkpoints_kept=work.checkpoints_kept,
            warnings=_about(work.model),
        )

    def of_run(
        self,
        spec: training.RunSpec,
        model_dir: Path | None = None,
        teacher_dirs: Sequence[Path] = (),
    ) -> Question | None:
        """None when nobody knows how large the model or its teacher is."""
        entry, folder, shape = self._model(spec.base_model.id, model_dir)
        if shape is None:
            return None
        warnings = list(_about(shape))
        dirs = dict(zip(spec.teachers, teacher_dirs, strict=False))
        teachers: dict[training.BaseModelRef, ModelShape] = {}
        to_load = 0
        for model in spec.teachers:
            its_entry, its_folder, its_shape = self._model(model.id, dirs.get(model))
            if its_shape is None:
                return None
            teachers[model] = its_shape
            if its_folder is None and model != spec.base_model:
                size = its_entry.download_bytes.value if its_entry else None
                to_load += size or its_shape.parameters * 2
        stages = []
        for number, stage in enumerate(spec.stages):
            settings, reinforcement = stage.settings, stage.reinforcement_settings
            teacher = stage.teacher
            answer = reinforcement.max_answer_tokens if reinforcement else 0
            if teacher:
                answer = teacher.longest_answer
            lengths = self._row_lengths(stage.dataset.version_id, stage.method)
            longest = settings.max_length  # Also with tools: nobody knows how much they answer.
            if lengths is None:
                warnings.append(
                    f"The rows of {_stage(spec, number)} could not be read, so the longest "
                    f"allowed row counts ({longest:,} tokens)."
                )
            elif lengths.is_complete and stage.tools is None:
                longest = max(min(longest, lengths.longest + answer), 1)
            elif not lengths.is_complete:
                warnings.append(
                    f"The dataset has {lengths.in_dataset:,} rows, and only the first {ROWS_READ:,} "
                    f"were read. So the longest allowed row counts ({longest:,} tokens)."
                )
            stages.append(
                StageLoad(
                    work=Workload(
                        model=shape,
                        method=_method(stage.method, spec.precision.weights_bits),
                        weight_bits=spec.precision.weights_bits,
                        adapter_rank=spec.adapter.rank,
                        batch_size=settings.batch_size,
                        gradient_accumulation=settings.gradient_accumulation,
                        longest_tokens=longest,
                        gradient_checkpointing=settings.gradient_checkpointing,
                        checkpoints_kept=spec.checkpoints.keep,
                        teacher=teachers[teacher.model] if teacher else None,
                        teacher_bits=teacher.weights_bits if teacher else 16,
                    ),
                    lengths=lengths,
                    epochs=settings.epochs,
                    max_steps=settings.max_steps,
                    has_reference=number > 0 or spec.start_from is not None,
                    learns=stage.method,
                    trains=spec.adapter.type,
                    answers=reinforcement.answers_per_question if reinforcement else 1,
                    longest_answer=answer,
                )
            )
        return Question(
            shape=shape,
            stages=tuple(stages),
            kind=spec.target.kind,
            model_id=spec.base_model.id,
            model_is_here=folder is not None,
            download_bytes=entry.download_bytes.value if entry else None,
            teacher_download_bytes=to_load,
            checkpoints_kept=spec.checkpoints.keep,
            warnings=tuple(warnings),
        )

    def _model(
        self, model_id: str, folder: Path | None
    ) -> tuple[ModelEntry | None, Path | None, ModelShape | None]:
        """What the catalogue says, its files on this computer, and its size."""
        entry, folder = self._entry(model_id), folder or self._folder(model_id)
        shape = (_shape_in(folder) if folder else None) or (_shape_of(entry) if entry else None)
        return entry, folder, shape

    def _entry(self, model_id: str) -> ModelEntry | None:
        try:
            return self._catalogue().get_model(model_id)
        except CatalogueError:
            return None

    def _folder(self, model_id: str) -> Path | None:
        try:
            return self._catalogue().local_files(model_id).folder
        except CatalogueError:
            return None

    def _row_lengths(self, version_id: str, method: training.Method) -> Lengths | None:
        try:
            return self._lengths.of(self._datasets(), version_id, method)
        except DatasetsError:
            return None


def with_changes(question: Question, change: Callable[[Workload], Workload]) -> Question:
    """The same question with other settings in every stage."""
    stages = tuple(replace(stage, work=change(stage.work)) for stage in question.stages)
    return replace(question, stages=stages)


def _stage(spec: training.RunSpec, number: int) -> str:
    return "the dataset" if len(spec.stages) == 1 else f"stage {number + 1}"


def _method(method: training.Method, bits: int) -> Method:
    if method is training.Method.DPO:
        return Method.DPO
    return {16: Method.LORA, 8: Method.QLORA_8BIT, 4: Method.QLORA_4BIT}[bits]


def _about(shape: ModelShape) -> tuple[str, ...]:
    if shapes.is_known(shape):
        return ()
    if shape.architecture and not shapes.missing_fields(shape):
        reason = f"The app does not know models of the type {shape.architecture}"
    else:
        reason = "The app knows only the size of this model and not its parts"
    return (f"{reason}. So the estimate is careful, with {memory.UNKNOWN_SHARE:.0%} added.",)


def _shape_of(entry: ModelEntry) -> ModelShape | None:
    parameters = entry.parameters.value
    if parameters is None:
        return None
    parts = entry.architecture
    if parts is None:
        return ModelShape(parameters=parameters)
    is_mixture = entry.active_parameters.value not in (None, parameters)
    return ModelShape(
        parameters=parameters,
        layers=parts.layers,
        hidden_size=parts.hidden_size,
        attention_heads=parts.attention_heads,
        key_value_heads=parts.key_value_heads,
        intermediate_size=parts.intermediate_size,
        vocabulary_size=parts.vocabulary_size,
        # A mixture of experts has many small tables, so its type counts as unknown.
        architecture=f"{parts.name} (mixture of experts)" if is_mixture else parts.name,
    )


def _shape_in(folder: Path) -> ModelShape | None:
    """From the files of the model, which are exact. None when they cannot be read."""
    try:
        config = json.loads((folder / "config.json").read_text(encoding="utf-8"))
        parameters = sum(_parameters(file) for file in folder.glob("*.safetensors"))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not parameters or not isinstance(config, dict):
        return None
    return shapes.from_config(config, parameters)


def _parameters(file: Path) -> int:
    """The number of values in a safetensors file. Only its header is read."""
    with file.open("rb") as source:
        size = int.from_bytes(source.read(8), "little")
        if size > 100_000_000:
            raise ValueError("This is not a safetensors file.")
        header = json.loads(source.read(size))
    return sum(
        math.prod(entry["shape"]) for name, entry in header.items() if name != "__metadata__"
    )
