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


@dataclass(frozen=True, slots=True, kw_only=True)
class StageLoad:
    """One stage of a run."""

    work: Workload
    """Its `longest_tokens` is the longest row, and never more than the run cuts to."""
    lengths: Lengths | None = None
    epochs: float = 1.0
    max_steps: int | None = None
    has_reference: bool = True
    """Only for preference tuning: it starts from an adapter and keeps a copy of it."""
    longest_answer: int = 0
    """Only with a teacher: the model writes answers of up to this many tokens."""

    def tokens(self) -> tuple[int, int] | None:
        """All tokens that this stage trains on, low and high. None when nobody knows."""
        work = self.work
        if self.lengths is not None:
            rows = self.lengths.rows
            low, high = self.lengths.total(work.longest_tokens - self.longest_answer)
            high += rows * self.longest_answer
        elif work.rows is not None and work.average_tokens is not None:
            rows = work.rows
            low = high = rows * work.average_tokens
        else:
            return None
        share = self.epochs
        if self.max_steps is not None:
            rows_in_a_step = work.batch_size * work.gradient_accumulation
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
    def has_teacher(self) -> bool:
        return any(stage.longest_answer or stage.work.teacher for stage in self.stages)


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
            settings, teacher = stage.settings, stage.teacher
            answer = teacher.longest_answer if teacher else 0
            lengths = self._row_lengths(stage.dataset.version_id)
            longest = settings.max_length
            if lengths is None:
                warnings.append(
                    f"The rows of {_stage(spec, number)} could not be read, so the longest "
                    f"allowed row counts ({longest:,} tokens)."
                )
            elif lengths.is_complete:
                longest = max(min(longest, lengths.longest + answer), 1)
            else:
                warnings.append(
                    f"The dataset has {lengths.rows:,} rows, and only the first {ROWS_READ:,} "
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
                    longest_answer=answer,
                    epochs=settings.epochs,
                    max_steps=settings.max_steps,
                    has_reference=number > 0 or spec.start_from is not None,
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

    def _row_lengths(self, version_id: str) -> Lengths | None:
        try:
            return self._lengths.of(self._datasets(), version_id)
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
