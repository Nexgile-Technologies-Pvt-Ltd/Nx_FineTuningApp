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
import time
import warnings
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import torch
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
    Teacher,
    tuning_name,
)
from peft import LoraConfig, PeftConfig, PeftModel, get_peft_model
from transformers import AutoModelForCausalLM, BitsAndBytesConfig, TrainerCallback, set_seed
from transformers.trainer_callback import PrinterCallback, ProgressCallback
from trl.chat_template_utils import get_training_chat_template

from nx_trainer import __version__
from nx_trainer.agents import Simulator, no_network
from nx_trainer.checkpoints import Found
from nx_trainer.failures import WorkerFailure, out_of_memory
from nx_trainer.reinforcement import GraderDesk, Rewards
from nx_trainer.session import Result, Session
from nx_trainer.stage import (
    Next,
    Prepared,
    StageRun,
    prepare_stage,
    read_tokenizer,
    run_stages,
    split_memory,
)
from nx_trainer.trainers import REFERENCE, Checked, available_methods, tools_for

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
        teachers = [stage.teacher.weights_bits for stage in spec.stages if stage.teacher]
        fewest = min([spec.precision.weights_bits, *teachers])
        if fewest != 16:
            problem = quantization_problem()
            if problem:
                raise WorkerFailure(
                    "quantization_not_available",
                    f"Weights in {fewest} bits cannot be loaded here. {problem}",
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
        methods = available_methods()
        prepared = [
            prepare_stage(session, tokenizer, number, template, methods)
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
        if spec.adapter.type is AdapterType.NONE or isinstance(names, str):
            return
        reads_the_layer = method.compares or method is Method.DISTIL_ON_POLICY
        if reads_the_layer and "lm_head" in names:
            name = method.short_name if method is Method.DISTIL_ON_POLICY else "preference tuning"
            raise WorkerFailure(
                "adapter_on_the_output_layer",
                f"{name[0].upper()}{name[1:]} cannot train an adapter on the output layer "
                "(lm_head).",
                "Leave lm_head out of the layers of the adapter.",
            )

    def _no_memory(self, session: Session) -> WorkerFailure:
        stage = session.spec.stages[session.stage]
        device = "The GPU" if self.cuda else "The computer"
        return out_of_memory(stage, session.spec.precision.weights_bits, device)

    def load_model(
        self, session: Session, folder: Path, *, whole: bool = False, bits: int | None = None
    ) -> Any:
        """The model of a folder, with its weights in 16, 8 or 4 bits. With `whole` they are in
        32 bits, because every weight is trained. In 16 bits, most steps are too small to change a
        weight. `bits` is for another model than the one of the run."""
        bits = bits or session.spec.precision.weights_bits
        dtype = FORMATS.get(session.compute, torch.bfloat16)
        if self.cuda and session.compute is ComputeFormat.FP32:
            has_bf16 = torch.cuda.is_bf16_supported(including_emulation=False)
            dtype = torch.bfloat16 if has_bf16 else torch.float16
        if whole:
            dtype = torch.float32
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
                folder,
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


class TorchStage(StageRun):
    """One stage with TRL."""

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
        self.rewards: Rewards | None = None
        """Only for reinforcement tuning."""
        self.simulators: tuple[Simulator, Simulator] | None = None
        """Only for tool-using agents: the simulator of training, and the one of the test."""
        if (tool_set := prepared[number].tools) is not None:
            self.simulators = (
                Simulator(tool_set, test=False),
                Simulator(tool_set, test=True),
            )
        self.trainer: Any = None
        self.teacher_bytes = 0
        self.weights_file, self.adapter_format = "adapter_model.safetensors", AdapterFormat.PEFT
        if self.is_whole:
            self.weights_file, self.adapter_format = "model.safetensors", AdapterFormat.MODEL

    def train(self, found: Found) -> None:
        set_seed(self.session.spec.seed)
        # With full tuning, a second stage goes on from the whole model of the first one.
        folder = (self.start_adapter() if self.is_whole else None) or self.session.model_dir
        model = self.backend.load_model(self.session, folder, whole=self.is_whole)
        # Quantised layers store two weights in one number, so ask the model and do not count.
        self.session.parameters = int(model.num_parameters())
        trainer = self._trainer(model)
        self.checkpoint_bytes = sum(
            # A save writes the reference too, for a moment.
            3 * value.nbytes if value.requires_grad else value.nbytes
            for name, value in trainer.model.named_parameters()
            if value.requires_grad or f".{REFERENCE}." in name
        )
        if self.is_whole:
            self.result_bytes = (
                self.checkpoint_bytes // 6
            )  # Of three numbers in 32 bits, one in 16.
            self.require_room()
        self.session.phase(PhaseName.TRAINING, self.number)
        resume = str(found.path) if found.path else None
        if self.simulators is None:
            trainer.train(resume_from_checkpoint=resume)
            return
        with no_network():
            trainer.train(resume_from_checkpoint=resume)

    def _model_with_adapter(self, model: Any) -> tuple[Any, LoraConfig | None]:
        """The model with an existing adapter, or the settings for a new one."""
        if self.is_whole:
            model.requires_grad_(True)
            return model, None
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
            use_dora=adapter.type is AdapterType.DORA,
            task_type="CAUSAL_LM",
        )

    def _put_on(self, model: Any, new_adapter: LoraConfig) -> Any:
        """A new adapter, made as TRL makes it for its other methods."""
        model = get_peft_model(model, new_adapter)
        if self.session.spec.precision.weights_bits != 16 and (
            self.session.compute is ComputeFormat.BF16
        ):
            for name, value in model.named_parameters():
                # The steps of a magnitude can be too small for 16 bits.
                if value.requires_grad and "lora_magnitude_vector" not in name:
                    value.data = value.data.to(torch.bfloat16)
        return model

    def _check_shape(self, config: Any) -> None:
        """The adapter keeps its own shape, so the run file has to say the same."""
        adapter = self.session.spec.adapter
        kind = AdapterType.DORA if config.use_dora else AdapterType.LORA
        if (kind, config.r, config.lora_alpha) != (adapter.type, adapter.rank, adapter.alpha):
            raise WorkerFailure(
                "adapter_does_not_fit",
                f"The adapter to start from is a {tuning_name(kind, 16)} adapter with rank "
                f"{config.r} and alpha {config.lora_alpha}, and this run asks for "
                f"{tuning_name(adapter.type, 16)} with rank {adapter.rank} and alpha "
                f"{adapter.alpha}.",
                "Use the type, the rank and the alpha of the adapter.",
            )

    def _trainer(self, model: Any) -> Any:
        settings, spec = self.stage.settings, self.session.spec
        teacher = self._teacher(model)
        model, new_adapter = self._model_with_adapter(model)
        # Everything the methods share.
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
            "gradient_accumulation_steps": self.rows.accumulation,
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
        reinforcement = self.stage.reinforcement_settings
        if reinforcement is not None:
            desk = GraderDesk(self.session, self.number, self.is_cancelled)
            self.rewards = Rewards(
                self.session,
                self.number,
                reinforcement,
                desk,
                self.rows.train,  # type: ignore[arg-type]
                self.simulators,
                self.max_turns,
            )
        if self.simulators is not None:
            check_tool_calls(self.tokenizer, self.session.spec.base_model.id)
        tools = tools_for(
            self.stage.method,
            beta=settings.beta,
            batch_size=settings.batch_size,
            seed=spec.seed,
            train=self.rows.train,
            validation=self.rows.validation,
            reinforcement=reinforcement,
            rewards=self.rewards,
            simulator=self.simulators[0] if self.simulators else None,
            max_turns=self.max_turns,
            teacher=teacher,
        )
        for name in tools.unknown:
            del shared[name]
        if new_adapter is not None and not tools.makes_the_adapter:
            model, new_adapter = self._put_on(model, new_adapter), None
        # With an adapter to start from, TRL keeps a frozen copy of it as the reference. Without
        # one, the reference is the base model.
        trainer = tools.trainer(
            model=model,
            args=tools.settings(**shared, **tools.extra),
            train_dataset=tools.train,
            eval_dataset=tools.validation,
            processing_class=self.tokenizer,
            peft_config=new_adapter,
            **tools.made_with,
        )
        if self.rewards is not None:
            self.rewards.end_tokens = frozenset(trainer.eos_token_ids)
        else:
            # Otherwise each checkpoint gets a copy of the tokenizer, which never changes.
            trainer.processing_class = None
        self.trainer = trainer
        self._name_the_base(trainer.model)
        trainer.stage_run = self
        for unwanted in (PrinterCallback, ProgressCallback):
            trainer.remove_callback(unwanted)
        trainer.add_callback(Watcher(self, trainer))
        return trainer

    @property
    def max_turns(self) -> int:
        tools = self.stage.tools
        return tools.max_turns if tools is not None else 0

    def _teacher(self, model: Any) -> tuple[Teacher, Any] | None:
        """The teacher of this stage, after a check that it means the same words."""
        choice, session = self.stage.teacher, self.session
        if choice is None:
            return None
        from nx_trainer.on_policy import (
            check_vocabulary,
            end_answers_with_the_turn,
            load_teacher,
        )

        folder = session.teacher_folder(self.number)
        kept = session.inputs.stages[self.number].teacher_adapter if choice.adapter else None
        adapter = session.folder.resolve(kept) if kept else None
        if choice.adapter and (adapter is None or not adapter.is_dir()):
            raise WorkerFailure(
                "teacher_missing",
                "The run file names the adapter of a teacher, and its files are not in the run "
                "folder.",
                "Start the run again, so that it is prepared again.",
            )
        teacher = load_teacher(self.backend, session, choice, folder, adapter)
        sizes = [one.config.get_text_config().vocab_size for one in (model, teacher)]
        check_vocabulary(self.tokenizer, folder, (sizes[0], sizes[1]))
        end_answers_with_the_turn(model, self.tokenizer)
        session.teacher_parameters = int(teacher.num_parameters())
        self.teacher_bytes = sum(value.nbytes for value in teacher.parameters())
        return choice, teacher

    def _name_the_base(self, model: Any) -> None:
        """The adapter's own settings file names the base model by its ID and commit, and not
        by a folder on this computer."""
        base = self.session.spec.base_model
        if self.is_whole:
            model.config._name_or_path = base.id
            return
        for config in model.peft_config.values():
            config.base_model_name_or_path, config.revision = base.id, base.commit

    def check_with_graders(self, step: int) -> Next:
        """Reinforcement tuning: the test score on validation questions takes the place of the
        validation loss."""
        assert self.rewards is not None and self.stage.reinforcement_settings is not None
        answers = self.stage.reinforcement_settings.max_answer_tokens
        size = self.stage.settings.batch_size

        def write(rows: Sequence[Any]) -> list[tuple[Any, list[int]]]:
            if self.simulators is not None:
                talks: list[tuple[Any, list[int]]] = self.trainer.converse(
                    rows, self.simulators[1], self.max_turns, answers
                )
                return talks
            written: list[tuple[Any, list[int]]] = self.trainer.answer_questions(
                rows, answers, size
            )
            return written

        started = time.monotonic()
        score, tricked = self.rewards.check(step, self.rows.validation, write)  # type: ignore[arg-type]
        self._slowest_check = max(self._slowest_check, time.monotonic() - started)
        return self.report_test_score(step, score, tricked=tricked)

    def write_result(self, source: Path, target: Path) -> None:
        if not self.is_whole:
            super().write_result(source, target)
            return
        half = "float16" if self.session.compute is ComputeFormat.FP16 else "bfloat16"
        self.write_whole_model(source, target, half)


class Watcher(TrainerCallback):
    """Turns what the trainer does into events, and tells it when to stop."""

    # The order in transformers: step begin, step end, log, evaluate, save.

    def __init__(self, run: TorchStage, trainer: Any) -> None:
        self.run = run
        self.trainer = trainer
        self._grader_check = False
        """Reinforcement tuning checks with the graders after the step is logged, and not with
        the evaluation of the trainer."""

    def on_step_begin(self, args: Any, state: Any, control: Any, **_: Any) -> None:
        self.run.step_begins()

    def on_substep_end(self, args: Any, state: Any, control: Any, **_: Any) -> None:
        if self.run.is_cancelled():
            control.should_training_stop = True

    def on_step_end(self, args: Any, state: Any, control: Any, **_: Any) -> None:
        after = self.run.step_ends(state.global_step, loops=self.trainer.new_loops())
        control.should_evaluate, control.should_save = after.check, after.save
        control.should_training_stop = control.should_training_stop or after.stop
        if self.run.rewards is not None:
            self._grader_check, control.should_evaluate = after.check, False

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
            **self.trainer.measured(),
        )
        if not good:
            control.should_training_stop = True
            control.should_evaluate = control.should_save = self._grader_check = False
            return
        if step == 1 or control.should_evaluate or self._grader_check:
            self._memory(step)
        if self.run.rewards is not None:
            self.run.rewards.step_event(step)
        if self._grader_check:
            self._grader_check = False
            after = self.run.check_with_graders(step)
            control.should_save = control.should_save or after.save
            control.should_training_stop = control.should_training_stop or after.stop

    def on_evaluate(self, args: Any, state: Any, control: Any, **_: Any) -> None:
        run, checked = self.run, self.run.checked
        run.checked = Checked()
        after = run.report_check(
            state.global_step, checked.loss.value, checked.margin, **self.trainer.measured()
        )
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
                whole=self.run.is_whole,
                teacher=self.run.teacher_bytes,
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
    if not getattr(tokenizer, "chat_template", None):
        return None
    try:
        found: str | None = get_training_chat_template(tokenizer, require_prefix_preservation=False)
    except ValueError:
        return None
    return found


def memory_parts(
    model: Any,
    optimizer: Any,
    *,
    whole: bool = False,
    teacher: int = 0,
    highest: int,
    reserved: int,
    used: int,
) -> dict[str, int]:
    """The measured memory, in the parts of the memory chart."""
    states = optimizer.state_dict()["state"].values() if optimizer is not None else ()
    return split_memory(
        frozen=sum(p.nbytes for p in model.parameters() if not p.requires_grad),
        trained=sum(p.nbytes for p in model.parameters() if p.requires_grad),
        whole=whole,
        teacher=teacher,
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


def check_tool_calls(tokenizer: Any, model_id: str) -> None:
    """TRL 1.20.0 reads tool calls only from chat templates that it knows. Say so before the
    weights are loaded, and not after the first step."""
    from trl.chat_template_utils import add_response_schema, supports_tool_calling

    readable = supports_tool_calling(tokenizer)
    if readable and getattr(tokenizer, "response_template", None) is None:
        if getattr(tokenizer, "response_schema", None) is None:
            add_response_schema(tokenizer)
        readable = (
            getattr(tokenizer, "response_template", None) is not None
            or getattr(tokenizer, "response_schema", None) is not None
        )
    if not readable:
        raise WorkerFailure(
            "model_cannot_call_tools",
            f"The chat template of {model_id} cannot write tool calls, or the training library "
            "cannot read the tool calls that it writes.",
            "Choose a base model with one of the chat templates that TRL 1.20.0 knows, such as "
            "Qwen 2.5 or 3, Llama 3.1 or 3.2, Gemma 4, GPT-OSS or DeepSeek V3.",
        )
