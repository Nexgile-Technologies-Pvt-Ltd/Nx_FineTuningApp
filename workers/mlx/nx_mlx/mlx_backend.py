"""Trains with MLX on the GPU of a Mac.

MLX-LM loads the model, adds the adapter and quantises. The steps are made here and not by its
own `train`, because that has no way to pause, to go on from a checkpoint, or to count only the
answers of a conversation with several questions.
Written against mlx 0.33.0 and mlx-lm 0.32.2. docs/decisions/E14.8.md says what it relies on.
"""

# MLX lives only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import platform
import shutil
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from typing import Any

import mlx.core as mx
import mlx.nn as nn
import mlx.optimizers as optim
from mlx.utils import tree_flatten, tree_map, tree_map_with_path, tree_unflatten
from mlx_lm.utils import get_total_parameters, load_config, load_model, quantize_model
from nx_engine.contracts.training import (
    AdapterFormat,
    AdapterType,
    ComputeFormat,
    DeviceInfo,
    GpuUse,
    MemoryEvent,
    Method,
    PhaseName,
    RunSpec,
    TargetKind,
    tuning_name,
)
from nx_trainer.checkpoints import Found
from nx_trainer.failures import RunPaused, WorkerFailure, out_of_memory
from nx_trainer.rows import IGNORED, ChatRow
from nx_trainer.session import Result, Session
from nx_trainer.stage import (
    Prepared,
    StageRun,
    copy_tokenizer,
    prepare_stage,
    read_tokenizer,
    run_stages,
    split_memory,
)

from nx_mlx import __version__
from nx_mlx.adapter import (
    WEIGHTS,
    add_adapter,
    new_settings,
    read_arrays,
    read_settings,
    read_weights,
    write_adapter,
    write_arrays,
)
from nx_mlx.mac import Pressure, memory_pressure
from nx_mlx.plan import Batch, filled, learning_rate, steps_of_epoch

METHODS = (Method.SFT, Method.CONTINUED_PRETRAINING)
"""What MLX-LM 0.32.2 can train. Everything else needs a GPU server."""

GROUP_SIZE = 64
"""Weights that share one scale when they are quantised. The standard value of MLX-LM."""

OPTIMIZER = "optimizer.safetensors"

FORMATS = {ComputeFormat.BF16: mx.bfloat16, ComputeFormat.FP32: mx.float32}


class MlxBackend:
    name = f"nx_mlx {__version__}"

    def __init__(self) -> None:
        self.metal = mx.metal.is_available()
        if self.metal:
            # MLX may use what macOS recommends, and waits for free memory beyond that. Its own
            # standard is half as much again, which leaves too little for the other apps.
            mx.set_memory_limit(self.memory_limit)

    @property
    def memory_limit(self) -> int:
        """What macOS recommends that the GPU uses. It is about two thirds of the memory."""
        return int(mx.device_info()["max_recommended_working_set_size"])

    # Before the training

    def devices(self) -> tuple[DeviceInfo, ...]:
        if not self.metal:
            return (DeviceInfo(kind="cpu", name=platform.processor() or platform.machine()),)
        info = mx.device_info()
        return (
            DeviceInfo(
                kind="apple",
                name=info["device_name"],
                memory_bytes=info["memory_size"],
                driver=f"macOS {platform.mac_ver()[0]}",
            ),
        )

    def choose_format(self, spec: RunSpec) -> tuple[ComputeFormat, str | None]:
        if spec.target.kind is TargetKind.LOCAL_CPU:
            mx.set_default_device(mx.cpu)
        elif spec.target.kind is not TargetKind.LOCAL_APPLE:
            raise WorkerFailure(
                "wrong_worker",
                "This worker trains only on Apple Silicon, and the run was made for another kind "
                "of computer.",
                "Choose this Mac as the target, or send the run to the GPU server.",
            )
        elif not self.metal:
            raise WorkerFailure(
                "no_gpu",
                "This computer has no Apple Silicon GPU that MLX can use.",
                "Use a Mac with an M1 or a later chip, or send the run to a GPU server.",
            )
        missing = next((s.method for s in spec.stages if s.method not in METHODS), None)
        if missing:
            raise WorkerFailure(
                "method_needs_gpu_server",
                f"Preference tuning ({missing.short_name}) does not work on Apple Silicon, because "
                "MLX-LM does not have it.",
                "Choose a GPU server as the target, or train only the supervised part here.",
            )
        wanted = spec.precision.compute
        if spec.adapter.type is AdapterType.NONE:
            # MLX calculates in the type of the weights. In 16 bits, most steps of full tuning are
            # too small to change a weight.
            return ComputeFormat.FP32, (
                None
                if wanted in (ComputeFormat.AUTO, ComputeFormat.FP32)
                else f"Full tuning on a Mac calculates in fp32, and not in {wanted.value}, because "
                "small changes of a weight get lost in 16 bits."
            )
        if wanted is ComputeFormat.FP16:
            return ComputeFormat.BF16, (
                "MLX trains in bf16 and not in fp16, because small gradients become zero in fp16. "
                "The run uses bf16 instead."
            )
        return ComputeFormat.BF16 if wanted is ComputeFormat.AUTO else wanted, None

    # The run

    def train(self, session: Session) -> Result:
        tokenizer = read_tokenizer(session.model_dir)
        prepared = [
            prepare_stage(session, tokenizer, number, methods=METHODS)
            for number in range(len(session.spec.stages))
        ]

        def one_stage(number: int) -> Result:
            try:
                return MlxStage(self, session, tokenizer, prepared, number).run()
            except (RuntimeError, MemoryError) as error:
                # MLX has no type of its own for this.
                text = str(error).lower()
                if isinstance(error, MemoryError) or "malloc" in text or "memory" in text:
                    stage, bits = session.spec.stages[number], session.spec.precision.weights_bits
                    raise out_of_memory(stage, bits, "The Mac") from None
                raise
            finally:
                mx.clear_cache()

        return run_stages(session, one_stage)

    def load_model(self, session: Session, folder: Path) -> Any:
        """The model of a folder, with its weights in 16, 8 or 4 bits, or in 32 when all of them
        are trained."""
        bits = session.spec.precision.weights_bits
        try:
            config = load_config(folder)
            now = (config.get("quantization") or {}).get("bits", 16)
            if now not in (16, bits):
                raise WorkerFailure(
                    "weights_already_quantised",
                    f"The weights of this base model are already in {now} bits, and the run asks "
                    f"for {bits}.",
                    f"Choose {now} bits, or the same model in its original size.",
                )
            # Nothing is read before it is needed, so the quantised model never has its full
            # size in memory.
            model, config = load_model(folder, lazy=True, trust_remote_code=False)
        except (OSError, KeyError, ValueError) as error:
            text = (str(error).strip().splitlines() or [type(error).__name__])[0][:200]
            unknown = "not supported" in text
            raise WorkerFailure(
                "model_type_not_supported" if unknown else "model_not_loaded",
                f"MLX does not support this type of model: {text}"
                if unknown
                else f"The base model cannot be loaded: {text}",
                "Choose another base model, or send the run to a GPU server."
                if unknown
                else "Import the base model again, or choose another one.",
            ) from None
        cast = getattr(model, "cast_predicate", lambda _name: True)
        dtype = FORMATS[session.compute]
        model.update(
            tree_map_with_path(
                lambda name, value: (
                    value.astype(dtype)
                    if mx.issubdtype(value.dtype, mx.floating) and cast(name)
                    else value
                ),
                model.parameters(),
            )
        )
        if now != bits:
            model, _ = quantize_model(model, config, GROUP_SIZE, bits)
        mx.eval(model.parameters())
        return model


class MlxStage(StageRun):
    """One stage with MLX."""

    model: Any
    optimizer: Any
    settings_of_adapter: dict[str, Any]

    def __init__(
        self,
        backend: MlxBackend,
        session: Session,
        tokenizer: Any,
        prepared: Sequence[Prepared],
        number: int,
    ) -> None:
        super().__init__(session, prepared, number)
        self.backend = backend
        self.padding = tokenizer.pad_token_id
        self.weights_file, self.adapter_format = WEIGHTS, AdapterFormat.MLX
        if self.is_whole:
            self.weights_file, self.adapter_format = "model.safetensors", AdapterFormat.MLX_MODEL
        # MLX-LM has no preference tuning, and `prepare_stage` refuses it here.
        self.train_rows = [row for row in self.rows.train if isinstance(row, ChatRow)]
        self.check_rows = [row for row in self.rows.validation if isinstance(row, ChatRow)]
        self.warned_about_memory = False

    def train(self, found: Found) -> None:
        session, settings = self.session, self.stage.settings
        mx.random.seed(session.spec.seed)
        # With full tuning, a second stage goes on from the whole model of the first one.
        folder = (self.start_adapter() if self.is_whole else None) or session.model_dir
        self.model = self.backend.load_model(session, folder)
        session.parameters = int(get_total_parameters(self.model))
        if not self.is_whole:
            self._add_adapter()
        if settings.gradient_checkpointing:
            save_memory(self.model)
        # The numbers of PyTorch, so that a run file means the same on both.
        self.optimizer = optim.AdamW(
            learning_rate=0.0, weight_decay=settings.weight_decay, bias_correction=True
        )
        self.optimizer.init(self.model.trainable_parameters())
        self.checkpoint_bytes = 3 * _bytes(self.model.trainable_parameters())
        if self.is_whole:
            self.result_bytes = (
                self.checkpoint_bytes // 6
            )  # Of three numbers in 32 bits, one in 16.
            self.require_room()
        if found.path:
            self._restore(found.path)
        mx.eval(self.model.trainable_parameters(), self.optimizer.state)
        self.model.train()
        steps = Steps(self.model, self.optimizer, settings.max_grad_norm)
        session.phase(PhaseName.TRAINING, self.number)
        self._loop(steps)

    def _add_adapter(self) -> None:
        start, wanted = self.start_adapter(), self.session.spec.adapter
        if start is None:
            self.settings_of_adapter = new_settings(self.model, wanted)
            add_adapter(self.model, self.settings_of_adapter, wanted.type)
            return
        config = read_settings(start)
        self.check_adapter(start, config.get("base_model") or {})
        kind = AdapterType(config["fine_tune_type"])
        if kind is not wanted.type:
            raise WorkerFailure(
                "adapter_does_not_fit",
                f"The adapter to start from is a {tuning_name(kind, 16)} adapter, and this run "
                f"asks for {tuning_name(wanted.type, 16)}.",
                f"Choose {tuning_name(kind, 16)}, or start without an adapter.",
            )
        self.settings_of_adapter = config["lora_parameters"]
        add_adapter(self.model, self.settings_of_adapter, kind)
        read_weights(start / WEIGHTS, self.model)

    def _loop(self, steps: Steps) -> None:
        settings, total = self.stage.settings, self.rows.total_steps
        plan: list[list[Batch]] = []
        epoch_now = -1
        per_epoch = len(steps_of_epoch(self.train_rows, settings, ""))
        for step in range(self.session.step + 1, total + 1):
            epoch, place = divmod(step - 1, per_epoch)
            if epoch != epoch_now:
                order = f"{self.session.spec.seed}/{self.number}/{epoch}"
                plan, epoch_now = steps_of_epoch(self.train_rows, settings, order), epoch
            rate = learning_rate(settings, step, total)
            self.step_begins()
            done = self._step(steps, plan[place], rate)
            if done is None:
                return  # The user cancelled in the middle.
            loss, grad_norm = done
            self._look_at_memory(step)
            after = self.step_ends(step)
            good = self.report_step(
                step,
                epoch=step / per_epoch,
                learning_rate=rate,
                loss=loss,
                grad_norm=grad_norm,
                gpus=self._gpu_use(),
            )
            if not good:
                return
            if step == 1 or after.check:
                self._report_memory(step)
            if after.check:
                check = self.report_check(step, self._validate(steps))
                after.save, after.stop = after.save or check.save, after.stop or check.stop
            if after.save and self._weights_are_numbers(step):
                self.save(step, self._write)
                self.report_save(step)
            if after.stop or self.failure:
                return

    def _step(
        self, steps: Steps, batches: Sequence[Batch], rate: float
    ) -> tuple[float, float] | None:
        """The loss and the size of the gradients."""
        # Each answer token of the whole step counts the same, in whichever batch it is.
        answers = _counted(batches)
        loss, gradients = 0.0, None
        for batch in batches:
            part, gradients = steps.add(*self._arrays(batch), 1 / answers, gradients)
            loss += part
            self.session.tokens += sum(len(row.input_ids) for row in batch)
            if self.is_cancelled():
                return None
        return loss, steps.apply(gradients, rate)

    def _validate(self, steps: Steps) -> float:
        """The mean loss of an answer token of the validation rows."""
        rows, size = self.check_rows, self.stage.settings.batch_size
        batches = [rows[start : start + size] for start in range(0, len(rows), size)]
        total = 0.0
        self.model.eval()
        for batch in batches:
            total += steps.loss(*self._arrays(batch))
            self.session.forward_tokens += sum(len(row.input_ids) for row in batch)
        self.model.train()
        mx.clear_cache()
        return total / _counted(batches)

    def _arrays(self, batch: Batch) -> tuple[Any, Any]:
        ids, labels = filled(batch, self.padding, self.stage.settings.max_length)
        return mx.array(ids, dtype=mx.int32), mx.array(labels, dtype=mx.int32)

    # Checkpoints

    def _weights_are_numbers(self, step: int) -> bool:
        weights = tree_flatten(self.model.trainable_parameters())
        if all(mx.isfinite(value).all().item() for _, value in weights):
            return True
        self.failure = self.not_a_number(step)
        return False

    def _write(self, folder: Path) -> None:
        spec = self.session.spec
        if self.is_whole:
            write_arrays(folder / self.weights_file, dict(tree_flatten(self.model.parameters())))
            for name in ("config.json", "generation_config.json"):
                if (self.session.model_dir / name).is_file():
                    shutil.copyfile(self.session.model_dir / name, folder / name)
            # A run can end early, and then its best checkpoint is the model that people use.
            copy_tokenizer(self.session.model_dir, folder)
        else:
            write_adapter(
                folder,
                self.model,
                self.settings_of_adapter,
                spec.adapter.type,
                spec.base_model,
                spec.precision.weights_bits,
            )
        state = dict(tree_flatten(self.optimizer.state))
        write_arrays(folder / OPTIMIZER, state | {"random": mx.random.state[0]})

    def write_result(self, source: Path, target: Path) -> None:
        if self.is_whole:
            self.write_whole_model(source, target, "bfloat16")
        else:
            super().write_result(source, target)

    def _restore(self, folder: Path) -> None:
        read_weights(folder / self.weights_file, self.model)
        saved = read_arrays(folder / OPTIMIZER)
        # The state of MLX is two numbers of 32 bits, and a seed is these two in one.
        high, low = saved.pop("random").tolist()
        mx.random.seed(high << 32 | low)
        self.optimizer.state = tree_unflatten(list(saved.items()))

    # Memory

    def _look_at_memory(self, step: int) -> None:
        """A Mac has one memory for everything. When it runs out, macOS ends the training in a
        way that no program can catch, or slows down every app. So stop before that."""
        pressure = memory_pressure() if self.backend.metal else None
        if pressure is Pressure.CRITICAL:
            self.pause(
                RunPaused(
                    "memory_tight",
                    "The memory of this Mac is full, because other apps need it too. The run is "
                    f"paused and saved at step {step}.",
                    "Close apps that you do not need, then resume the run. If it happens again, "
                    "use a smaller batch size or a smaller base model.",
                )
            )
        elif pressure is Pressure.WARNING and not self.warned_about_memory:
            self.warned_about_memory = True
            self.session.warn(
                "memory_nearly_full",
                "The memory of this Mac is nearly full. If it gets worse, the run is saved and "
                "paused.",
                "Close apps that you do not need.",
                stage=self.number,
                step=step,
            )

    def _gpu_use(self) -> tuple[GpuUse, ...]:
        if not self.backend.metal:
            return ()
        used = mx.get_active_memory() + mx.get_cache_memory()
        return (GpuUse(index=0, use_percent=None, memory_used_bytes=used),)

    def _report_memory(self, step: int) -> None:
        if not self.backend.metal:
            return
        self.session.event(
            MemoryEvent,
            stage=self.number,
            step=step,
            device=0,
            limit_bytes=self.backend.memory_limit,
            **memory_parts(self.model, self.optimizer, whole=self.is_whole),
        )
        mx.reset_peak_memory()


def _counted(batches: Sequence[Batch]) -> int:
    """Answer tokens. The first token of a row is never predicted, so it cannot count."""
    return sum(label != IGNORED for batch in batches for row in batch for label in row.labels[1:])


class Steps:
    """The calculations. MLX compiles each of them once for every size of a batch."""

    def __init__(self, model: Any, optimizer: Any, max_grad_norm: float) -> None:
        self._optimizer = optimizer
        self._changing = (model.trainable_parameters, lambda: optimizer.state)
        state = [model.state, optimizer.state, mx.random.state]
        compiled: Callable[..., Any] = partial(mx.compile, inputs=state, outputs=state)
        gradients_of = nn.value_and_grad(model, loss_of_answers)

        @compiled
        def add(ids: Any, labels: Any, share: Any, before: Any) -> Any:
            loss, gradients = gradients_of(model, ids, labels, share)
            if before is not None:
                gradients = tree_map(lambda one, other: one + other, gradients, before)
            return loss, gradients

        @compiled
        def apply(gradients: Any) -> Any:
            gradients, size = optim.clip_grad_norm(gradients, max_grad_norm)
            optimizer.update(model, gradients)
            return size

        @compiled
        def loss(ids: Any, labels: Any) -> Any:
            return loss_of_answers(model, ids, labels, 1.0)

        self._add, self._apply, self._loss = add, apply, loss

    def add(self, ids: Any, labels: Any, share: float, before: Any) -> tuple[float, Any]:
        """The gradients of one batch, added to those before it."""
        loss, gradients = self._add(ids, labels, mx.array(share, mx.float32), before)
        mx.eval(loss, gradients)
        return loss.item(), gradients

    def apply(self, gradients: Any, rate: float) -> float:
        """Changes the adapter. Gives the size of the gradients before they were limited."""
        self._optimizer.learning_rate = rate
        size = self._apply(gradients)
        mx.eval(size, *(part() for part in self._changing))
        # Rows have many lengths, and MLX keeps memory for each of them.
        mx.clear_cache()
        return float(size.item())

    def loss(self, ids: Any, labels: Any) -> float:
        """The sum over the answer tokens."""
        return float(self._loss(ids, labels).item())


def loss_of_answers(model: Any, ids: Any, labels: Any, share: Any) -> Any:
    """`share` is the part of the whole step that one token makes up."""
    wanted = labels[:, 1:]
    counts = wanted != IGNORED
    guesses = model(ids[:, :-1]).astype(mx.float32)
    losses = nn.losses.cross_entropy(guesses, mx.where(counts, wanted, 0))
    return (losses * counts).sum() * share


def save_memory(model: Any) -> None:
    """Gradient checkpointing: each block is calculated again on the way back, instead of kept.

    As `grad_checkpoint` of MLX-LM, which changes the class of a block. That must happen once
    for each class, also when a run has several stages or a model several kinds of blocks.
    """
    for kind in {type(block) for block in model.layers}:
        if getattr(kind, "nx_saves_memory", False):
            continue
        kind.nx_saves_memory = True
        kind.__call__ = _calculated_twice(kind.__call__)


def _calculated_twice(call: Any) -> Any:
    def checkpointed(block: Any, *arguments: Any, **named: Any) -> Any:
        if not block.training:
            return call(block, *arguments, **named)

        def inner(parameters: Any, *arguments: Any, **named: Any) -> Any:
            block.update(parameters)
            return call(block, *arguments, **named)

        return mx.checkpoint(inner)(block.trainable_parameters(), *arguments, **named)

    return checkpointed


def memory_parts(model: Any, optimizer: Any, *, whole: bool = False) -> dict[str, int]:
    """The measured memory, in the parts of the memory chart."""
    trained = _bytes(model.trainable_parameters())
    active, cache = mx.get_active_memory(), mx.get_cache_memory()
    highest = max(mx.get_peak_memory(), active)
    return split_memory(
        frozen=_bytes(model.parameters()) - trained,
        trained=trained,
        whole=whole,
        optimizer=_bytes(optimizer.state),
        highest=highest,
        reserved=active + cache,
        used=active + cache,
    )


def _bytes(tree: Any) -> int:
    return sum(value.nbytes for _, value in tree_flatten(tree))


__all__ = ["MlxBackend", "MlxStage", "loss_of_answers", "memory_parts"]
