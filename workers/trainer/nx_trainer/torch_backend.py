"""Trains with PyTorch, TRL and PEFT.

TRL calculates the loss and the steps. This file decides what goes in, watches each step,
saves checkpoints that can be trusted, and stops in time.
Written against transformers 5.27.1, TRL 1.20.0 and PEFT 0.22.0. docs/decisions/E14.2.md says
which parts of them it relies on.
"""

# The training libraries live only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import math
import shutil
import time
import warnings
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import torch
from datasets import Dataset
from nx_engine.contracts.training import (
    AdapterFormat,
    AdapterResult,
    CheckpointEvent,
    CheckpointReason,
    ComputeFormat,
    ControlCommand,
    DeviceInfo,
    GpuUse,
    MemoryEvent,
    Method,
    PhaseName,
    RowsEvent,
    RunSpec,
    Stage,
    StepEvent,
    TargetKind,
    ValidationEvent,
    file_digest,
    finite,
    write_atomic,
)
from peft import LoraConfig, PeftConfig, PeftModel
from transformers import (
    AutoModelForCausalLM,
    AutoTokenizer,
    BitsAndBytesConfig,
    TrainerCallback,
    set_seed,
)
from transformers.trainer_callback import PrinterCallback, ProgressCallback
from trl.chat_template_utils import get_training_chat_template
from trl.trainer.sft_config import SFTConfig
from trl.trainer.sft_trainer import SFTTrainer

from nx_trainer import __version__
from nx_trainer.checkpoints import folder_bytes, read_json, rotate, seal
from nx_trainer.failures import RunPaused, WorkerFailure, is_disk_full, out_of_memory
from nx_trainer.pace import Pace
from nx_trainer.rows import (
    ChatEncoder,
    ChatRow,
    RowReport,
    encode_chat_rows,
    padding_token,
    read_rows,
)
from nx_trainer.session import STAGE_DONE, Result, RunCancelled, Session
from nx_trainer.stopping import BestTracker

SMALL_VALIDATION_SET = 50
"""Fewer rows than this make the validation loss jump (proposed, our choice)."""

# PEFT looks for the base model under its ID to see whether somebody changed its vocabulary.
# Nobody did: the worker never adds a token.
warnings.filterwarnings("ignore", message="Could not find a config file in")

FORMATS = {ComputeFormat.BF16: torch.bfloat16, ComputeFormat.FP16: torch.float16}


def _pynvml() -> Any:
    """NVIDIA's own library, for the driver and the use of the GPU. None without it."""
    try:
        import pynvml

        pynvml.nvmlInit()
    except Exception:
        return None
    return pynvml


@dataclass(slots=True)
class Prepared:
    """The rows of one stage as tokens."""

    train: Any
    validation: Any | None
    report: RowReport
    total_steps: int
    check_every: int | None
    work: float
    """Tokens that all epochs calculate with. It compares the length of two stages."""


class TorchBackend:
    name = f"nx_trainer {__version__}"

    def __init__(self) -> None:
        self.cuda = torch.cuda.is_available()
        self._nvml = _pynvml() if self.cuda else None

    # Before the training

    def devices(self) -> tuple[DeviceInfo, ...]:
        if not self.cuda:
            import platform

            return (DeviceInfo(kind="cpu", name=platform.processor() or platform.machine()),)
        driver = None
        if self._nvml:
            driver = str(self._nvml.nvmlSystemGetDriverVersion())
        # One process uses one GPU. The engine chooses it with CUDA_VISIBLE_DEVICES.
        properties = torch.cuda.get_device_properties(0)
        return (
            DeviceInfo(
                kind="nvidia",
                name=properties.name,
                memory_bytes=properties.total_memory,
                driver=driver,
            ),
        )

    def choose_format(self, spec: RunSpec) -> tuple[ComputeFormat, str | None]:
        self._check_target(spec)
        wanted = spec.precision.compute
        if self.cuda:
            has_bf16 = torch.cuda.is_bf16_supported(including_emulation=False)
            best = ComputeFormat.BF16 if has_bf16 else ComputeFormat.FP16
            device = torch.cuda.get_device_name(0)
        else:
            best, device = ComputeFormat.BF16, "The processor"
        if wanted is ComputeFormat.AUTO:
            return best, None
        possible = {best, ComputeFormat.FP32}
        if self.cuda:
            possible.add(ComputeFormat.FP16)
        if wanted in possible:
            return wanted, None
        return best, f"{device} does not support {wanted.value}. The run uses {best.value} instead."

    def _check_target(self, spec: RunSpec) -> None:
        if not self.cuda and spec.target.kind is not TargetKind.LOCAL_CPU:
            raise WorkerFailure(
                "no_gpu",
                "This worker found no NVIDIA GPU that PyTorch can use.",
                "Check the GPU under Compute, or send the run to a GPU server.",
            )
        if spec.precision.weights_bits != 16:
            problem = quantization_problem()
            if problem:
                raise WorkerFailure(
                    "quantization_not_available",
                    f"Weights in {spec.precision.weights_bits} bits cannot be loaded here. "
                    f"{problem}",
                    "Load the weights in 16 bits, or use a computer with an NVIDIA GPU.",
                )

    # The run

    def train(self, session: Session) -> Result:
        spec = session.spec
        tokenizer = self._tokenizer(session)
        # Read all rows first. A problem in the second stage then shows now, and not after a
        # night of the first one.
        prepared = [self._rows(session, tokenizer, number) for number in range(len(spec.stages))]
        result: Result | None = None
        for number in range(session.stage, len(spec.stages)):
            session.stage = number
            session.step = 0
            session.best_step = None
            if session.is_done(number):
                result = _finished(session, number)
                continue
            session.stop_if_told()
            try:
                result = StageRun(self, session, tokenizer, prepared, number).run()
            except torch.OutOfMemoryError:
                raise self._no_memory(session) from None
            except (RuntimeError, MemoryError) as error:
                # On the processor, and for some drivers, the error has no type of its own.
                text = str(error).lower()
                if isinstance(error, MemoryError) or "out of memory" in text:
                    raise self._no_memory(session) from None
                raise
            finally:
                if self.cuda:
                    torch.cuda.empty_cache()
        assert result is not None
        return result

    def _no_memory(self, session: Session) -> WorkerFailure:
        stage = session.spec.stages[session.stage]
        device = "The GPU" if self.cuda else "The computer"
        return out_of_memory(stage, session.spec.precision.weights_bits, device)

    def _tokenizer(self, session: Session) -> Any:
        try:
            tokenizer = AutoTokenizer.from_pretrained(
                session.model_dir, local_files_only=True, trust_remote_code=False
            )
        except (OSError, ValueError) as error:
            raise WorkerFailure(
                "tokenizer_missing",
                f"The tokenizer of the base model cannot be read: {type(error).__name__}.",
                "Import the base model again.",
            ) from None
        tokenizer.pad_token_id = padding_token(tokenizer)
        return tokenizer

    def _rows(self, session: Session, tokenizer: Any, number: int) -> Prepared:
        session.phase(PhaseName.READING_ROWS, number)
        stage, files = session.spec.stages[number], session.inputs.stages[number]
        settings = stage.settings
        encoder = ChatEncoder(tokenizer, marked_template(tokenizer))
        report = RowReport()
        if stage.method is not Method.SFT:
            raise WorkerFailure(
                "method_not_available",
                f"This worker cannot train with the method {stage.method.value} yet.",
                "Update the training pack, or choose supervised tuning.",
            )
        train = encode_chat_rows(
            read_rows(session.folder.path, files.train), encoder, settings.max_length, report
        )
        train_tokens = report.total_tokens
        validation: list[ChatRow] = []
        if files.validation:
            validation = encode_chat_rows(
                read_rows(session.folder.path, files.validation),
                encoder,
                settings.max_length,
                report,
            )
        per_step = settings.batch_size * settings.gradient_accumulation
        steps_per_epoch = max(
            1,
            math.ceil(math.ceil(len(train) / settings.batch_size) / settings.gradient_accumulation),
        )
        total = math.ceil(settings.epochs * steps_per_epoch)
        if settings.max_steps is not None:
            total = min(total, settings.max_steps)
        session.event(
            RowsEvent,
            stage=number,
            train_rows=len(train),
            validation_rows=len(validation),
            cut_rows=report.cut_rows,
            dropped_rows=report.dropped_rows,
            dropped=tuple(report.dropped),
            longest_tokens=report.longest_tokens,
            total_tokens=report.total_tokens,
            answer_tokens=report.answer_tokens,
            total_steps=total,
        )
        if encoder.only_last_answer:
            session.warn(
                "only_last_answer",
                f"In {encoder.only_last_answer} conversations only the last answer counts, "
                "because the chat template of this model writes earlier answers differently.",
                stage=number,
            )
        _check_row_count(session, stage, number, len(train), report, per_step)
        check_every = self._check_every(session, number, total, len(validation))
        return Prepared(
            train=_dataset(train),
            validation=_dataset(validation) if validation else None,
            report=report,
            total_steps=total,
            check_every=check_every,
            work=train_tokens * total / steps_per_epoch,
        )

    def _check_every(
        self, session: Session, number: int, total: int, validation_rows: int
    ) -> int | None:
        validation = session.spec.validation
        if validation_rows == 0:
            session.warn(
                "no_validation_rows",
                "This dataset has no validation rows. Early stopping is off, and nobody can see "
                "whether the model learns the rows by heart. The last step is the result.",
                "Choose a dataset version with a validation part.",
                stage=number,
            )
            return None
        if validation_rows < SMALL_VALIDATION_SET:
            session.warn(
                "few_validation_rows",
                f"There are only {validation_rows} validation rows, so the validation loss can "
                "jump up and down by chance.",
                f"Use at least {SMALL_VALIDATION_SET} rows to validate.",
                stage=number,
            )
        return validation.every_steps or max(1, total // 10)

    def load_model(self, session: Session) -> Any:
        """The base model, with its weights in 16, 8 or 4 bits."""
        bits = session.spec.precision.weights_bits
        dtype = FORMATS.get(session.compute, torch.bfloat16)
        if self.cuda and session.compute is ComputeFormat.FP32:
            has_bf16 = torch.cuda.is_bf16_supported(including_emulation=False)
            dtype = torch.bfloat16 if has_bf16 else torch.float16
        quantization = None
        if bits == 8:
            quantization = BitsAndBytesConfig(load_in_8bit=True)  # type: ignore[no-untyped-call]
        elif bits == 4:
            quantization = BitsAndBytesConfig(  # type: ignore[no-untyped-call]
                load_in_4bit=True,
                bnb_4bit_quant_type="nf4",
                bnb_4bit_use_double_quant=True,
                bnb_4bit_compute_dtype=dtype,
            )
        try:
            model = AutoModelForCausalLM.from_pretrained(
                session.model_dir,
                dtype=dtype,
                quantization_config=quantization,
                device_map={"": 0 if self.cuda else "cpu"},
                use_safetensors=True,
                trust_remote_code=False,
                use_kernels=False,
                local_files_only=True,
            )
        except (OSError, ValueError) as error:
            if "out of memory" in str(error).lower():
                raise
            raise WorkerFailure(
                "model_not_loaded",
                f"The base model cannot be loaded: {str(error).strip().splitlines()[0][:200]}",
                "Import the base model again, or choose another one.",
            ) from None
        model.config.use_cache = False
        return model


def quantization_problem() -> str | None:
    """Why weights in 8 or 4 bits cannot be loaded on this computer. None when they can."""
    try:
        import bitsandbytes  # noqa: F401
    except ImportError:
        return "The library bitsandbytes is not in this training pack."
    except Exception as error:
        return f"The library bitsandbytes does not start: {type(error).__name__}."
    return None


def _dataset(rows: Sequence[ChatRow]) -> Dataset:
    return Dataset.from_dict(
        {"input_ids": [row.input_ids for row in rows], "labels": [row.labels for row in rows]}
    )


def _check_row_count(
    session: Session, stage: Stage, number: int, rows: int, report: RowReport, per_step: int
) -> None:
    settings = stage.settings
    if rows == 0:
        reason = report.dropped[0].reason if report.dropped else "The dataset is empty."
        raise WorkerFailure(
            "no_rows_left",
            f"No row of stage {number + 1} can be used. The first reason: {reason}",
            f"Set the longest row above {settings.max_length} tokens, or check the dataset.",
        )
    if rows < settings.batch_size:
        raise WorkerFailure(
            "fewer_rows_than_a_batch",
            f"Stage {number + 1} has {rows} rows to train on, and one batch needs "
            f"{settings.batch_size}.",
            f"Add rows, or set the batch size to {rows}.",
        )
    if rows < per_step:
        session.warn(
            "less_than_one_step",
            f"All {rows} rows together are fewer than the {per_step} rows of one step, so each "
            "epoch is one small step.",
            "Lower gradient accumulation, or add rows.",
            stage=number,
        )


def _finished(session: Session, number: int) -> Result:
    folder = session.adapter_folder(number)
    adapter = AdapterResult.model_validate(read_json(folder / STAGE_DONE))
    session.step = session.best_step = adapter.step
    return Result(
        "finished", "The run was finished before.", number, adapter.step, adapter.step, adapter
    )


class StageRun:
    """One stage, from the model to its adapter."""

    def __init__(
        self,
        backend: TorchBackend,
        session: Session,
        tokenizer: Any,
        prepared: Sequence[Prepared],
        number: int,
    ) -> None:
        self.backend = backend
        self.session = session
        self.tokenizer = tokenizer
        self.rows = prepared[number]
        self.later = prepared[number + 1 :]
        self.number = number
        self.stage = session.spec.stages[number]
        validation = session.spec.validation
        self.tracker = BestTracker(
            validation.patience,
            validation.min_change,
            validation.early_stopping and self.rows.validation is not None,
        )
        self.stopped_early = False
        self.failure: WorkerFailure | None = None
        self.command: ControlCommand | None = None

    def run(self) -> Result:
        session = self.session
        found = session.find_checkpoint(self.number)
        if found.state:
            self.tracker.restore(dict(found.state.tracker))
            session.tokens = max(session.tokens, found.state.tokens)
            session.forward_tokens = found.state.forward_tokens
            session.step = found.state.step
            session.best_step = self.tracker.best_step
        session.phase(PhaseName.LOADING_MODEL, self.number)
        set_seed(session.spec.seed)
        model = self.backend.load_model(session)
        session.parameters = _parameters(model)
        trainer = self._trainer(model)
        session.phase(PhaseName.TRAINING, self.number)
        trainer.train(resume_from_checkpoint=str(found.path) if found.path else None)
        if self.failure:
            raise self.failure
        if self.command is ControlCommand.CANCEL:
            raise RunCancelled
        if self.command is ControlCommand.PAUSE:
            raise RunPaused("pause", "The run is paused. Resume goes on from this step.")
        session.phase(PhaseName.SAVING, self.number)
        return self._finish()

    def _start_adapter(self) -> Path | None:
        """The adapter this stage goes on from: that of the stage before, or an older run's."""
        if self.number > 0:
            return self.session.adapter_folder(self.number - 1)
        if self.session.inputs.start_adapter:
            return self.session.folder.resolve(self.session.inputs.start_adapter)
        return None

    def _model_with_adapter(self, model: Any) -> tuple[Any, LoraConfig | None]:
        """The model with an existing adapter, or the settings for a new one."""
        start = self._start_adapter()
        if start is not None:
            self._check_adapter(start)
            return PeftModel.from_pretrained(model, str(start), is_trainable=True), None
        adapter = self.session.spec.adapter
        modules = adapter.target_modules
        return model, LoraConfig(
            r=adapter.rank,
            lora_alpha=adapter.alpha,
            lora_dropout=adapter.dropout,
            target_modules=modules if isinstance(modules, str) else list(modules),
            task_type="CAUSAL_LM",
        )

    def _check_adapter(self, start: Path) -> None:
        spec = self.session.spec
        weights = start / "adapter_model.safetensors"
        wanted = spec.start_from.adapter_digest if spec.start_from and self.number == 0 else None
        if not weights.is_file() or (wanted and file_digest(weights) != wanted):
            raise WorkerFailure(
                "adapter_changed",
                "The adapter to start from is missing or is not the one that was chosen.",
                "Choose the adapter again on the launch screen.",
            )
        config = PeftConfig.from_pretrained(str(start))
        made = read_json(start / STAGE_DONE) or {}
        base = made.get("base_model") or {
            "id": config.base_model_name_or_path,
            "commit": config.revision,
        }
        if base != spec.base_model.model_dump():
            raise WorkerFailure(
                "adapter_of_another_model",
                f"This adapter was trained on {base.get('id')} at commit "
                f"{str(base.get('commit'))[:12]}, and this run uses {spec.base_model.id} at "
                f"commit {spec.base_model.commit[:12]}.",
                "Choose the base model of the adapter, or start without an adapter.",
            )

    def _trainer(self, model: Any) -> Any:
        settings, spec = self.stage.settings, self.session.spec
        model, new_adapter = self._model_with_adapter(model)
        # Everything the two methods share.
        shared: dict[str, Any] = {
            "output_dir": str(self.session.stage_checkpoints(self.number)),
            "num_train_epochs": settings.epochs,
            "max_steps": settings.max_steps or -1,
            "learning_rate": settings.learning_rate,
            "lr_scheduler_type": (
                "constant_with_warmup"
                if settings.scheduler.value == "constant"
                else settings.scheduler.value
            ),
            "warmup_steps": math.ceil(settings.warmup_ratio * self.rows.total_steps),
            "per_device_train_batch_size": settings.batch_size,
            "per_device_eval_batch_size": settings.batch_size,
            "gradient_accumulation_steps": settings.gradient_accumulation,
            "activation_checkpointing": settings.gradient_checkpointing,
            "weight_decay": settings.weight_decay,
            "max_grad_norm": settings.max_grad_norm,
            "bf16": self.session.compute is ComputeFormat.BF16,
            "fp16": self.session.compute is ComputeFormat.FP16,
            "use_cpu": not self.backend.cuda,
            "seed": spec.seed,
            "data_seed": spec.seed,
            "max_length": settings.max_length,
            # The callback below decides when to check and when to save.
            "eval_strategy": "no",
            "save_strategy": "no",
            "logging_steps": 1,
            "logging_nan_inf_filter": False,
            "disable_tqdm": True,
            "report_to": "none",
            "push_to_hub": False,
        }
        trainer = WatchedSFTTrainer(
            model=model,
            args=SFTConfig(**shared, dataset_kwargs={"skip_prepare_dataset": True}),
            train_dataset=self.rows.train,
            eval_dataset=self.rows.validation,
            processing_class=self.tokenizer,
            peft_config=new_adapter,
        )
        # Otherwise each checkpoint gets a copy of the tokenizer, which never changes.
        trainer.processing_class = None
        self._name_the_base(trainer.model)
        trainer.stage_run = self
        for unwanted in (PrinterCallback, ProgressCallback):
            trainer.remove_callback(unwanted)
        trainer.add_callback(Watcher(self, trainer))
        return trainer

    def _name_the_base(self, model: Any) -> None:
        """The adapter's own settings file names the base model by its ID and commit, and not
        by a folder on this computer."""
        for config in model.peft_config.values():
            config.base_model_name_or_path = self.session.spec.base_model.id
            config.revision = self.session.spec.base_model.commit

    def _finish(self) -> Result:
        """Copy the best checkpoint into the folder of the result."""
        session, step = self.session, self.session.step
        best = self.tracker.best_step
        used = best if best is not None else step
        source = session.stage_checkpoints(self.number) / f"checkpoint-{used}"
        target = session.adapter_folder(self.number)
        shutil.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True)
        for name in ("adapter_model.safetensors", "adapter_config.json"):
            shutil.copyfile(source / name, target / name)
        adapter = AdapterResult(
            path=session.relative(target),
            digest=file_digest(target / "adapter_model.safetensors"),
            format=AdapterFormat.PEFT,
            base_model=session.spec.base_model,
            weights_bits=session.spec.precision.weights_bits,
            stage=self.number,
            step=used,
        )
        write_atomic(target / STAGE_DONE, adapter.model_dump_json(by_alias=True, indent=2) + "\n")
        session.best_step = best
        if best is not None and self.tracker.checks > 1 and best == self._first_check():
            session.warn(
                "best_at_first_check",
                "The validation loss was lowest at the first check, so the later training did "
                "not help.",
                "Try a lower learning rate, more rows or fewer epochs.",
                stage=self.number,
                step=step,
            )
        if self.stopped_early:
            code = "stopped_early"
            message = (
                f"The validation loss did not improve in {self.tracker.without_improvement} "
                f"checks in a row, so the run stopped at step {step}. The result is the best "
                f"checkpoint, from step {used}."
            )
        else:
            code = "finished"
            message = f"The run is finished. The result is the checkpoint of step {used}."
        return Result(code, message, self.number, step, best, adapter)

    def _first_check(self) -> int | None:
        every = self.rows.check_every
        return None if every is None else min(every, self.rows.total_steps)


def _parameters(model: Any) -> int:
    """Quantised layers store two weights in one number, so ask the model and do not count."""
    return int(model.num_parameters())


class _Watched:
    """Goes in front of a TRL trainer. Counts tokens, and makes each save safe."""

    stage_run: StageRun

    def training_step(self, model: Any, inputs: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        self.stage_run.session.tokens += int(inputs["attention_mask"].sum())
        return super().training_step(model, inputs, *args, **kwargs)  # type: ignore[misc]

    def prediction_step(self, model: Any, inputs: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        self.stage_run.session.forward_tokens += int(inputs["attention_mask"].sum())
        return super().prediction_step(model, inputs, *args, **kwargs)  # type: ignore[misc]

    def create_model_card(self, *args: Any, **kwargs: Any) -> None:
        """TRL would write a web page about the model with paths of this computer in it."""

    def _save_checkpoint(self, model: Any, trial: Any) -> None:
        run = self.stage_run
        session, step = run.session, self.state.global_step  # type: ignore[attr-defined]
        stage_folder = session.stage_checkpoints(run.number)
        folder = stage_folder / f"checkpoint-{step}"
        broken = [
            name
            for name, value in self.model.named_parameters()  # type: ignore[attr-defined]
            if value.requires_grad and not bool(torch.isfinite(value).all())
        ]
        if broken:
            run.failure = run.failure or _not_a_number(run, step)
            self.control.should_training_stop = True  # type: ignore[attr-defined]
            return
        try:
            super()._save_checkpoint(model, trial)  # type: ignore[misc]
            seal(
                folder,
                run_id=session.inputs.run_id,
                run_file_digest=session.inputs.run_file_digest,
                base_model=session.spec.base_model,
                weights_bits=session.spec.precision.weights_bits,
                adapter=session.spec.adapter.model_dump(mode="json"),
                stage=run.number,
                step=step,
                tokens=session.tokens,
                forward_tokens=session.forward_tokens,
                tracker=run.tracker.state(),
                environment=session.environment,
            )
        except Exception as error:
            if not is_disk_full(error):
                raise
            shutil.rmtree(folder, ignore_errors=True)
            raise _disk_full(session, stage_folder) from None
        rotate(stage_folder, session.spec.checkpoints.keep, run.tracker.best_step)


class WatchedSFTTrainer(_Watched, SFTTrainer):
    pass


def _disk_full(session: Session, checkpoints: Path) -> RunPaused:
    good = [path for path in checkpoints.iterdir() if (path / "nx_checkpoint.json").exists()]
    if good:
        needed = max(folder_bytes(path) for path in good)
        text = f"about {max(1, math.ceil(needed / 1024**2))} MB"
    else:
        text = "more"
    return RunPaused(
        "disk_full",
        "The disk is full, so the checkpoint could not be saved. The older checkpoint is kept, "
        "and the run is paused.",
        f"Free {text} of space on the disk of the workspace, then resume the run.",
    )


def _not_a_number(run: StageRun, step: int) -> WorkerFailure:
    best = run.tracker.best_step
    kept = (
        f"The checkpoint of step {best} is kept."
        if best is not None
        else "No checkpoint of this stage was good."
    )
    rate = run.stage.settings.learning_rate
    return WorkerFailure(
        "not_a_number",
        f"The loss was not a number at step {step}, so the training went wrong. {kept}",
        f"Start again with a lower learning rate, for example {rate / 2:g} instead of {rate:g}.",
    )


class Watcher(TrainerCallback):
    """Turns what the trainer does into events, and tells it when to stop."""

    def __init__(self, run: StageRun, trainer: Any) -> None:
        self.run = run
        self.session = run.session
        self.trainer = trainer
        self.pace = Pace()
        self.step_started = 0.0
        self.step_seconds = 0.0
        self.tokens_before = 0
        self.pause_started = 0.0
        self.last_save = time.monotonic()
        self.save_reason = CheckpointReason.SCHEDULE
        self.last_step: dict[str, Any] = {}

    # The order in transformers: step begin, step end, log, evaluate, save.

    def on_step_begin(self, args: Any, state: Any, control: Any, **_: Any) -> None:
        self.step_started = time.monotonic()
        self.tokens_before = self.session.tokens

    def on_substep_end(self, args: Any, state: Any, control: Any, **_: Any) -> None:
        # A step can take a minute. A cancel does not wait for it.
        if self.session.command is ControlCommand.CANCEL:
            self.run.command = ControlCommand.CANCEL
            control.should_training_stop = True

    def on_step_end(self, args: Any, state: Any, control: Any, **_: Any) -> None:
        run, step = self.run, state.global_step
        last = step >= state.max_steps
        self.save_reason = CheckpointReason.SCHEDULE
        every = run.rows.check_every
        if every and (step % every == 0 or last):
            control.should_evaluate = True
        checkpoints = self.session.spec.checkpoints
        save_every = checkpoints.every_steps or every or max(1, run.rows.total_steps // 10)
        minutes = checkpoints.every_minutes
        if step % save_every == 0 or (
            minutes and time.monotonic() - self.last_save >= minutes * 60
        ):
            control.should_save = True
        if last:
            control.should_save = True
            self.save_reason = CheckpointReason.END
        command = self.session.command
        if command is not None:
            run.command = command
            control.should_training_stop = True
            if command is ControlCommand.PAUSE:
                control.should_save = True
                self.save_reason = CheckpointReason.PAUSE
            else:
                control.should_evaluate = control.should_save = False

    def on_log(
        self, args: Any, state: Any, control: Any, logs: dict[str, Any] | None = None, **_: Any
    ) -> None:
        logs = logs or {}
        if "loss" not in logs or "learning_rate" not in logs:
            return  # The summary at the end, or the result of a check.
        run, session, step = self.run, self.session, state.global_step
        seconds = time.monotonic() - self.step_started
        self.pace.step(seconds)
        session.step = step
        values, not_finite = finite(
            loss=_number(logs["loss"]),
            grad_norm=_number(logs.get("grad_norm")),
            margin=_number(logs.get("rewards/margins")),
            reward_chosen=_number(logs.get("rewards/chosen")),
            reward_rejected=_number(logs.get("rewards/rejected")),
        )
        session.event(
            StepEvent,
            stage=run.number,
            step=step,
            total_steps=state.max_steps,
            epoch=round(float(state.epoch or 0.0), 4),
            learning_rate=float(logs["learning_rate"]),
            not_finite=not_finite,
            tokens=session.tokens,
            tokens_per_second=round((session.tokens - self.tokens_before) / seconds, 1)
            if seconds > 0
            else None,
            gpus=self._gpu_use(),
            time_left_s=self._time_left(step, state.max_steps),
            **values,
        )
        # fp16 skips a step when its gradient is infinite and then goes on. That is normal.
        gradient_broke = "grad_norm" in not_finite and session.compute is not ComputeFormat.FP16
        if "loss" in not_finite or gradient_broke:
            run.failure = _not_a_number(run, step)
            control.should_training_stop = True
            control.should_evaluate = control.should_save = False
            return
        if step == 1 or control.should_evaluate:
            self._memory(step)
        self.pause_started = time.monotonic()

    def on_evaluate(
        self, args: Any, state: Any, control: Any, metrics: dict[str, Any] | None = None, **_: Any
    ) -> None:
        run, session, step = self.run, self.session, state.global_step
        loss = _number((metrics or {}).get("eval_loss"))
        loss = math.nan if loss is None else loss
        check = run.tracker.add(step, loss)
        session.best_step = run.tracker.best_step
        values, not_finite = finite(
            loss=loss, margin=_number((metrics or {}).get("eval_rewards/margins"))
        )
        session.event(
            ValidationEvent,
            stage=run.number,
            step=step,
            best=check.best,
            checks_without_improvement=check.without_improvement,
            not_finite=not_finite,
            **values,
        )
        if check.best and not control.should_save:
            control.should_save = True
            self.save_reason = CheckpointReason.BEST
        if check.stop and step < state.max_steps and run.command is None:
            run.stopped_early = True
            control.should_training_stop = True
            control.should_save = True
            self.save_reason = CheckpointReason.END

    def on_save(self, args: Any, state: Any, control: Any, **_: Any) -> None:
        run, session, step = self.run, self.session, state.global_step
        if self.pause_started:
            self.pace.check(time.monotonic() - self.pause_started)
        self.last_save = time.monotonic()
        folder = session.stage_checkpoints(run.number) / f"checkpoint-{step}"
        if not folder.is_dir():
            return  # The weights were not finite, so nothing was saved.
        session.event(
            CheckpointEvent,
            stage=run.number,
            step=step,
            path=session.relative(folder),
            bytes=folder_bytes(folder),
            reason=self.save_reason,
            best=run.tracker.best_step == step,
        )

    def _time_left(self, step: int, total: int) -> float | None:
        rows = self.run.rows
        checks = 0
        if rows.check_every:
            checks = math.ceil((total - step) / rows.check_every)
        later = sum(stage.work for stage in self.run.later) / max(rows.work, 1.0) * total
        return self.pace.left(total - step, checks, later)

    def _gpu_use(self) -> tuple[GpuUse, ...]:
        backend = self.run.backend
        if not backend.cuda:
            return ()
        use = None
        if backend._nvml:
            try:
                handle = backend._nvml.nvmlDeviceGetHandleByUUID(
                    f"GPU-{torch.cuda.get_device_properties(0).uuid}"
                )
                use = float(backend._nvml.nvmlDeviceGetUtilizationRates(handle).gpu)
            except Exception:
                use = None  # Some cards and remote desktops do not report it.
        free, total = torch.cuda.mem_get_info(0)
        return (GpuUse(index=0, use_percent=use, memory_used_bytes=total - free),)

    def _memory(self, step: int) -> None:
        if not self.run.backend.cuda:
            return
        free, limit = torch.cuda.mem_get_info(0)
        self.session.event(
            MemoryEvent,
            stage=self.run.number,
            step=step,
            device=0,
            limit_bytes=limit,
            **memory_parts(
                self.trainer.model,
                self.trainer.optimizer,
                highest=torch.cuda.max_memory_allocated(0),
                reserved=torch.cuda.memory_reserved(0),
                used=limit - free,
            ),
        )
        torch.cuda.reset_peak_memory_stats(0)


def marked_template(tokenizer: Any) -> str | None:
    """A copy of the model's chat template that marks the words of the assistant.

    TRL ships such copies for the templates it knows. For any other template it raises, and
    the encoder then looks for the answers in the text instead.
    """
    try:
        found: str | None = get_training_chat_template(tokenizer, require_prefix_preservation=False)
    except ValueError:
        return None
    return found


def memory_parts(
    model: Any, optimizer: Any, *, highest: int, reserved: int, used: int
) -> dict[str, int]:
    """Split the measured memory into the parts of the memory chart (VIS-3).

    The sizes of weights, adapter, gradients and optimiser are known. What is left of the
    highest use in a step are the activations and other passing values.
    """
    weights = sum(p.nbytes for p in model.parameters() if not p.requires_grad)
    adapter = sum(p.nbytes for p in model.parameters() if p.requires_grad)
    # Gradients exist only during a step. Each is as large as its weight.
    gradients = adapter
    states = optimizer.state_dict()["state"].values() if optimizer is not None else ()
    optimizer_bytes = sum(
        value.nbytes
        for state in states
        for value in state.values()
        if isinstance(value, torch.Tensor)
    )
    known = weights + adapter + gradients + optimizer_bytes
    activations = max(0, highest - known)
    cache = max(0, reserved - known - activations)
    other = max(0, used - known - activations - cache)
    return {
        "weights_bytes": weights,
        "adapter_bytes": adapter,
        "gradients_bytes": gradients,
        "optimizer_bytes": optimizer_bytes,
        "activations_bytes": activations,
        "cache_bytes": cache,
        "other_bytes": other,
        "total_bytes": known + activations + cache + other,
    }


def _number(value: Any) -> float | None:
    return None if value is None else float(value)


__all__ = ["TorchBackend", "memory_parts", "quantization_problem"]
