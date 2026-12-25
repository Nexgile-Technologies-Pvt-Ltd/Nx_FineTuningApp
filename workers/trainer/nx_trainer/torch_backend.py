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
import warnings
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import torch
from datasets import Dataset
from nx_engine.contracts.training import (
    AdapterFormat,
    ComputeFormat,
    DeviceInfo,
    GpuUse,
    MemoryEvent,
    Method,
    PhaseName,
    RunSpec,
    TargetKind,
)
from peft import LoraConfig, PeftConfig, PeftModel
from transformers import AutoModelForCausalLM, BitsAndBytesConfig, TrainerCallback, set_seed
from transformers.trainer_callback import PrinterCallback, ProgressCallback
from trl.chat_template_utils import get_training_chat_template
from trl.trainer.dpo_config import DPOConfig
from trl.trainer.dpo_trainer import DPOTrainer
from trl.trainer.sft_config import SFTConfig
from trl.trainer.sft_trainer import SFTTrainer

from nx_trainer import __version__
from nx_trainer.checkpoints import Found
from nx_trainer.failures import WorkerFailure, out_of_memory
from nx_trainer.rows import IGNORED, ChatRow, PreferenceRow
from nx_trainer.session import Result, Session
from nx_trainer.stage import (
    Prepared,
    StageRun,
    prepare_stage,
    read_tokenizer,
    run_stages,
    split_memory,
)

# PEFT looks for the base model under its ID to see whether somebody changed its vocabulary.
# Nobody did: the worker never adds a token.
warnings.filterwarnings("ignore", message="Could not find a config file in")

METHODS = (Method.SFT, Method.DPO)

REFERENCE = "ref"
"""The name that TRL gives to its frozen copy of the adapter in preference tuning."""

FORMATS = {ComputeFormat.BF16: torch.bfloat16, ComputeFormat.FP16: torch.float16}


def _pynvml() -> Any:
    """NVIDIA's own library, for the driver and the use of the GPU. None without it."""
    try:
        import pynvml

        pynvml.nvmlInit()
    except Exception:
        return None
    return pynvml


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
        for stage in session.spec.stages:
            self._check_output_layer(session.spec, stage.method)
        tokenizer = read_tokenizer(session.model_dir)
        template = marked_template(tokenizer)
        # Read all rows first. A problem in the second stage then shows now, and not after a
        # night of the first one.
        prepared = [
            prepare_stage(session, tokenizer, number, template, METHODS)
            for number in range(len(session.spec.stages))
        ]

        def one_stage(number: int) -> Result:
            try:
                return TorchStage(self, session, tokenizer, prepared, number).run()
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

        return run_stages(session, one_stage)

    @staticmethod
    def _check_output_layer(spec: RunSpec, method: Method) -> None:
        """TRL takes the probabilities from the output layer itself, without its adapter."""
        names = spec.adapter.target_modules
        if method is Method.DPO and not isinstance(names, str) and "lm_head" in names:
            raise WorkerFailure(
                "adapter_on_the_output_layer",
                "Preference tuning cannot train an adapter on the output layer (lm_head).",
                "Leave lm_head out of the layers of the adapter.",
            )

    def _no_memory(self, session: Session) -> WorkerFailure:
        stage = session.spec.stages[session.stage]
        device = "The GPU" if self.cuda else "The computer"
        return out_of_memory(stage, session.spec.precision.weights_bits, device)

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


def _dataset(rows: Sequence[ChatRow] | Sequence[PreferenceRow]) -> Dataset:
    names: tuple[str, ...] = ("input_ids", "labels")
    if rows and isinstance(rows[0], PreferenceRow):
        names = ("prompt_ids", "chosen_ids", "rejected_ids")
    return Dataset.from_dict({name: [getattr(row, name) for row in rows] for name in names})


@dataclass(slots=True)
class Checked:
    """The validation check that is running. TRL gives the mean of a batch, and the last batch
    can be smaller than the others, so each one counts with its size."""

    loss: float = 0.0
    margin: float = 0.0
    size: int = 0
    """Answer tokens, or pairs in preference tuning."""

    def add(self, size: int, loss: float, margin: float = 0.0) -> None:
        self.loss += loss * size
        self.margin += margin * size
        self.size += size

    def mean(self, total: float) -> float | None:
        return total / self.size if self.size else None


class TorchStage(StageRun):
    """One stage with TRL."""

    weights_file = "adapter_model.safetensors"
    adapter_format = AdapterFormat.PEFT

    def __init__(
        self,
        backend: TorchBackend,
        session: Session,
        tokenizer: Any,
        prepared: Sequence[Prepared],
        number: int,
    ) -> None:
        super().__init__(session, prepared, number)
        self.backend = backend
        self.tokenizer = tokenizer
        self.checked = Checked()

    def train(self, found: Found) -> None:
        set_seed(self.session.spec.seed)
        model = self.backend.load_model(self.session)
        # Quantised layers store two weights in one number, so ask the model and do not count.
        self.session.parameters = int(model.num_parameters())
        trainer = self._trainer(model)
        self.checkpoint_bytes = sum(
            # A save writes the reference too, for a moment.
            3 * value.nbytes if value.requires_grad else value.nbytes
            for name, value in trainer.model.named_parameters()
            if value.requires_grad or f".{REFERENCE}." in name
        )
        self.session.phase(PhaseName.TRAINING, self.number)
        trainer.train(resume_from_checkpoint=str(found.path) if found.path else None)

    def _model_with_adapter(self, model: Any) -> tuple[Any, LoraConfig | None]:
        """The model with an existing adapter, or the settings for a new one."""
        start = self.start_adapter()
        if start is not None:
            config = PeftConfig.from_pretrained(str(start))
            self.check_adapter(
                start, {"id": config.base_model_name_or_path, "commit": config.revision}
            )
            self._check_shape(config)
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

    def _check_shape(self, config: Any) -> None:
        """The adapter keeps its own shape, so the run file has to say the same."""
        adapter = self.session.spec.adapter
        if (config.r, config.lora_alpha) != (adapter.rank, adapter.alpha):
            raise WorkerFailure(
                "adapter_does_not_fit",
                f"The adapter to start from has rank {config.r} and alpha {config.lora_alpha}, "
                f"and this run asks for rank {adapter.rank} and alpha {adapter.alpha}.",
                "Use the rank and the alpha of the adapter.",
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
        is_dpo = self.stage.method is Method.DPO
        # TRL switches the dropout off in preference tuning, because the reference has none.
        args = (
            DPOConfig(**shared, beta=settings.beta)
            if is_dpo
            else SFTConfig(**shared, dataset_kwargs={"skip_prepare_dataset": True})
        )
        # With an adapter to start from, DPOTrainer keeps a frozen copy of it as the reference.
        # Without one, the reference is the base model.
        trainer = (WatchedDPOTrainer if is_dpo else WatchedSFTTrainer)(
            model=model,
            args=args,
            train_dataset=_dataset(self.rows.train),
            eval_dataset=_dataset(self.rows.validation) if self.rows.validation else None,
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


class _Watched:
    """Goes in front of a TRL trainer. Counts tokens, and makes each save safe."""

    stage_run: TorchStage
    reads_twice: ClassVar[bool] = False
    """The reference reads each row too."""

    def training_step(self, model: Any, inputs: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        tokens = int(inputs["attention_mask"].sum())
        self.stage_run.session.tokens += tokens
        if self.reads_twice:
            self.stage_run.session.forward_tokens += tokens
        return super().training_step(model, inputs, *args, **kwargs)  # type: ignore[misc]

    def prediction_step(self, model: Any, inputs: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        run = self.stage_run
        tokens = int(inputs["attention_mask"].sum())
        run.session.forward_tokens += 2 * tokens if self.reads_twice else tokens
        out = super().prediction_step(model, inputs, *args, **kwargs)  # type: ignore[misc]
        self.count_check(run.checked, inputs, float(out[0]))
        return out

    def count_check(self, checked: Checked, inputs: dict[str, Any], loss: float) -> None:
        raise NotImplementedError

    def create_model_card(self, *args: Any, **kwargs: Any) -> None:
        """TRL would write a web page about the model with paths of this computer in it."""

    def _load_optimizer_and_scheduler(self, checkpoint: str | None) -> None:
        """A checkpoint also brings the learning rate and the weight decay that it was made
        with. A fork can have others. For a resumed run these are the same numbers."""
        optimizer, scheduler = self.optimizer, self.lr_scheduler  # type: ignore[attr-defined]
        rates = [group["initial_lr"] for group in optimizer.param_groups]
        decays = [group["weight_decay"] for group in optimizer.param_groups]
        super()._load_optimizer_and_scheduler(checkpoint)  # type: ignore[misc]
        if checkpoint is None:
            return
        scheduler.base_lrs = rates
        for group, rate, decay in zip(optimizer.param_groups, rates, decays, strict=True):
            group["initial_lr"], group["weight_decay"] = rate, decay
        for group, now in zip(optimizer.param_groups, scheduler.get_lr(), strict=True):
            group["lr"] = now
        scheduler._last_lr = [group["lr"] for group in optimizer.param_groups]

    def _save_checkpoint(self, model: Any, trial: Any) -> None:
        run, step = self.stage_run, self.state.global_step  # type: ignore[attr-defined]
        broken = [
            name
            for name, value in self.model.named_parameters()  # type: ignore[attr-defined]
            if value.requires_grad and not bool(torch.isfinite(value).all())
        ]
        if broken:
            run.failure = run.failure or run.not_a_number(step)
            self.control.should_training_stop = True  # type: ignore[attr-defined]
            return

        def write(folder: Path) -> None:
            # Hugging Face chooses the same folder, `checkpoint-<step>`.
            super(_Watched, self)._save_checkpoint(model, trial)  # type: ignore[misc]
            # The reference never changes. A resume takes it from where the stage began.
            shutil.rmtree(folder / REFERENCE, ignore_errors=True)

        run.save(step, write)


class WatchedSFTTrainer(_Watched, SFTTrainer):
    def count_check(self, checked: Checked, inputs: dict[str, Any], loss: float) -> None:
        # Transformers takes the mean of the batches. Then a short answer counts more in a batch
        # of short ones, and two candidates with other batch sizes cannot be compared.
        checked.add(int((inputs["labels"][:, 1:] != IGNORED).sum()), loss)


class WatchedDPOTrainer(_Watched, DPOTrainer):
    reads_twice = True

    def _prepare_dataset(self, dataset: Any, *_: Any, **__: Any) -> Any:
        """The rows are tokens already, cut and checked in rows.py."""
        return dataset

    def count_check(self, checked: Checked, inputs: dict[str, Any], loss: float) -> None:
        # The first half of a batch are the better answers, and the second half the worse ones.
        margin = self._metrics["eval"]["rewards/margins"][-1]
        checked.add(len(inputs["input_ids"]) // 2, loss, margin)


class Watcher(TrainerCallback):
    """Turns what the trainer does into events, and tells it when to stop."""

    # The order in transformers: step begin, step end, log, evaluate, save.

    def __init__(self, run: TorchStage, trainer: Any) -> None:
        self.run = run
        self.trainer = trainer

    def on_step_begin(self, args: Any, state: Any, control: Any, **_: Any) -> None:
        self.run.step_begins()

    def on_substep_end(self, args: Any, state: Any, control: Any, **_: Any) -> None:
        if self.run.is_cancelled():
            control.should_training_stop = True

    def on_step_end(self, args: Any, state: Any, control: Any, **_: Any) -> None:
        after = self.run.step_ends(state.global_step)
        control.should_evaluate, control.should_save = after.check, after.save
        control.should_training_stop = control.should_training_stop or after.stop

    def on_log(
        self, args: Any, state: Any, control: Any, logs: dict[str, Any] | None = None, **_: Any
    ) -> None:
        logs = logs or {}
        if "loss" not in logs or "learning_rate" not in logs:
            return  # The summary at the end, or the result of a check.
        step = state.global_step
        good = self.run.report_step(
            step,
            epoch=float(state.epoch or 0.0),
            learning_rate=float(logs["learning_rate"]),
            loss=_number(logs["loss"]),
            grad_norm=_number(logs.get("grad_norm")),
            gpus=self._gpu_use(),
            margin=_number(logs.get("rewards/margins")),
            reward_chosen=_number(logs.get("rewards/chosen")),
            reward_rejected=_number(logs.get("rewards/rejected")),
        )
        if not good:
            control.should_training_stop = True
            control.should_evaluate = control.should_save = False
        elif step == 1 or control.should_evaluate:
            self._memory(step)

    def on_evaluate(self, args: Any, state: Any, control: Any, **_: Any) -> None:
        run, checked = self.run, self.run.checked
        run.checked = Checked()
        margin = checked.mean(checked.margin) if run.stage.method is Method.DPO else None
        after = run.report_check(state.global_step, checked.mean(checked.loss), margin)
        control.should_save = control.should_save or after.save
        control.should_training_stop = control.should_training_stop or after.stop

    def on_save(self, args: Any, state: Any, control: Any, **_: Any) -> None:
        self.run.report_save(state.global_step)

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
        self.run.session.event(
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
    """The measured memory, in the parts of the memory chart."""
    states = optimizer.state_dict()["state"].values() if optimizer is not None else ()
    return split_memory(
        weights=sum(p.nbytes for p in model.parameters() if not p.requires_grad),
        adapter=sum(p.nbytes for p in model.parameters() if p.requires_grad),
        optimizer=sum(
            value.nbytes
            for state in states
            for value in state.values()
            if isinstance(value, torch.Tensor)
        ),
        highest=highest,
        reserved=reserved,
        used=used,
    )


def _number(value: Any) -> float | None:
    return None if value is None else float(value)


__all__ = ["TorchBackend", "memory_parts", "quantization_problem"]
