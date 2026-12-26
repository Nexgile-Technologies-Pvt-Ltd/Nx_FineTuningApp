"""Says for each method and model size whether this computer can do it, and why."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from nx_engine.contracts.compute import (
    Ability,
    Gpu,
    GpuVendor,
    Machine,
    Method,
    ModelShape,
    OperatingSystem,
    Verdict,
    Workload,
)
from nx_engine.modules.compute import memory
from nx_engine.modules.compute.detect import ONLY_NVIDIA_AND_APPLE
from nx_engine.modules.compute.memory import text
from nx_engine.modules.compute.shapes import SIZE_NAMES

SERVER = "Send the run to a GPU server."
CHAT_SERVER = "Chat with the model on a GPU server."
SMALLER = "Choose a smaller model"
TOKENS = 2048
"""The row length behind the table (proposed). Longer rows need more memory."""
SHORT_TOKENS = 512

TRAINING_BITS = {
    Method.LORA: 16,
    Method.QLORA_8BIT: 8,
    Method.QLORA_4BIT: 4,
    Method.DPO: 4,
}
"""DPO is shown with 4-bit weights, because that is the least it needs."""


def choose_gpu(machine: Machine, wanted: str | None = None) -> Gpu | None:
    """The one the user wants if it is there, or else the strongest one."""
    for gpu in machine.gpus:
        if gpu.id == wanted:
            return gpu
    return max(
        machine.gpus,
        key=lambda gpu: (gpu.can_train, gpu.can_serve, gpu.memory_total_bytes or 0),
        default=None,
    )


def judge(machine: Machine, gpu: Gpu | None) -> list[Verdict]:
    verdicts = [_chat(machine, gpu, name, shape) for name, shape in SIZE_NAMES]
    for method in TRAINING_BITS:
        verdicts += [_training(machine, gpu, method, name, shape) for name, shape in SIZE_NAMES]
    return [_with_a_smaller_size(verdict, verdicts) for verdict in verdicts]


def _with_a_smaller_size(verdict: Verdict, verdicts: Sequence[Verdict]) -> Verdict:
    """Name the largest size that works, if there is one."""
    if SMALLER not in verdict.alternatives:
        return verdict
    working = [
        v
        for v in verdicts
        if v.method is verdict.method
        and v.parameters < verdict.parameters
        and v.ability in (Ability.RUNS, Ability.RUNS_SLOWLY)
    ]
    if working:
        largest = max(working, key=lambda v: v.parameters)
        advice = f"{SMALLER}: {largest.model_size} works here."
        alternatives = tuple(advice if a == SMALLER else a for a in verdict.alternatives)
    else:
        alternatives = tuple(a for a in verdict.alternatives if a != SMALLER)
    return replace(verdict, alternatives=alternatives)


# --- chat ------------------------------------------------------------------


def _chat(machine: Machine, gpu: Gpu | None, name: str, shape: ModelShape) -> Verdict:
    needed = memory.total(memory.chat(shape))

    def answer(
        ability: Ability,
        reason: str,
        available: int | None,
        *,
        missing: str | None = None,
        alternatives: tuple[str, ...] = (),
    ) -> Verdict:
        return Verdict(
            method=Method.CHAT,
            model_size=name,
            parameters=shape.parameters,
            ability=ability,
            reason=reason,
            missing=missing,
            alternatives=alternatives,
            needed_bytes=needed,
            available_bytes=available,
        )

    if gpu is not None and gpu.can_serve and (gpu.memory_free_bytes or 0) >= needed:
        return answer(
            Ability.RUNS,
            f"It needs about {text(needed)} on the GPU in 4 bits, and "
            f"{text(gpu.memory_free_bytes or 0)} is free.",
            gpu.memory_free_bytes,
        )
    free = machine.memory_free_bytes
    if free is None:
        return answer(
            Ability.UNKNOWN,
            f"It needs about {text(needed)}, but the free memory of this computer is unknown.",
            None,
            missing="The free memory of this computer could not be read.",
        )
    if free >= needed:
        return answer(
            Ability.RUNS_SLOWLY,
            f"It runs on the processor, which is slower than a GPU. It needs about "
            f"{text(needed)} of memory, and {text(free)} is free.",
            free,
        )
    total = machine.memory_total_bytes or 0
    if total * 0.8 >= needed:
        return answer(
            Ability.DOES_NOT_RUN,
            f"It needs about {text(needed)} of memory, and other programs leave only "
            f"{text(free)} free.",
            free,
            missing=f"{text(needed - free)} more free memory",
            alternatives=("Close other programs, then check again.", SMALLER, CHAT_SERVER),
        )
    return answer(
        Ability.DOES_NOT_RUN,
        f"It needs about {text(needed)} of memory, and {text(free)} is free.",
        free,
        missing=f"{text(needed - free)} more memory",
        alternatives=(SMALLER, CHAT_SERVER),
    )


# --- training --------------------------------------------------------------


def _training(
    machine: Machine, gpu: Gpu | None, method: Method, name: str, shape: ModelShape
) -> Verdict:
    bits = TRAINING_BITS[method]

    def need(tokens: int, weight_bits: int = bits) -> int:
        work = Workload(model=shape, method=method, weight_bits=weight_bits, longest_tokens=tokens)
        if gpu and gpu.vendor is GpuVendor.APPLE:
            return memory.total(memory.training_on_a_mac(work))
        small_scores = machine.os is OperatingSystem.LINUX
        return memory.total(memory.training(work, small_scores=small_scores))

    needed = need(TOKENS)
    available = gpu.memory_free_bytes if gpu else None

    def answer(
        ability: Ability,
        reason: str,
        *,
        missing: str | None = None,
        alternatives: tuple[str, ...] = (),
    ) -> Verdict:
        return Verdict(
            method=method,
            model_size=name,
            parameters=shape.parameters,
            ability=ability,
            reason=reason,
            missing=missing,
            alternatives=alternatives,
            needed_bytes=needed,
            available_bytes=available,
        )

    if machine.os is OperatingSystem.MACOS and machine.architecture != "arm64":
        return answer(
            Ability.DOES_NOT_RUN,
            "Intel Macs cannot train, because PyTorch and MLX no longer support them.",
            missing="An Apple Silicon processor",
            alternatives=(SERVER,),
        )
    if gpu is None:
        return answer(
            Ability.DOES_NOT_RUN,
            f"This computer has no GPU that can train. {ONLY_NVIDIA_AND_APPLE}",
            missing=f"An NVIDIA GPU with at least {text(needed)} of memory, or Apple Silicon",
            alternatives=(SERVER,),
        )
    if not gpu.can_train:
        alternatives = (gpu.next_step, SERVER) if gpu.next_step else (SERVER,)
        return answer(
            Ability.DOES_NOT_RUN,
            f"{gpu.name}: {gpu.problem or ONLY_NVIDIA_AND_APPLE}",
            missing=_what_is_missing(gpu),
            alternatives=alternatives,
        )
    if gpu.vendor is GpuVendor.APPLE and method is Method.DPO:
        return answer(
            Ability.DOES_NOT_RUN,
            "Preference tuning (DPO) does not run on Apple Silicon, because MLX-LM does "
            "not offer it.",
            missing="An NVIDIA GPU",
            alternatives=(SERVER, "Use LoRA or QLoRA on this Mac."),
        )
    if available is None:
        return answer(
            Ability.UNKNOWN,
            f"It needs about {text(needed)}, but the free memory of {gpu.name} is unknown.",
            missing="The memory of the GPU could not be read.",
            alternatives=(SERVER,),
        )
    if available >= needed:
        return answer(
            Ability.RUNS,
            f"It needs about {text(needed)} for rows of up to {TOKENS} tokens, and "
            f"{text(available)} is free.",
        )
    if available >= need(SHORT_TOKENS):
        return answer(
            Ability.RUNS,
            f"It runs with rows of up to {SHORT_TOKENS} tokens. Rows of {TOKENS} tokens "
            f"need about {text(needed)}, and {text(available)} is free.",
        )
    total = gpu.memory_total_bytes or 0
    short = text(needed - available)
    if total >= needed:
        return answer(
            Ability.DOES_NOT_RUN,
            f"It needs about {text(needed)}. The GPU has {text(total)}, and other programs "
            f"leave only {text(available)} free.",
            missing=f"{short} more free GPU memory",
            alternatives=("Close programs that use the GPU, then check again.", SMALLER, SERVER),
        )
    ways = [SMALLER, SERVER]
    if bits > 4 and available >= need(TOKENS, 4):
        ways.insert(0, "Load the weights in 4 bits (QLoRA). That fits.")
    return answer(
        Ability.DOES_NOT_RUN,
        f"It needs about {text(needed)}, and {text(available)} of {text(total)} is free.",
        missing=f"{short} more GPU memory",
        alternatives=tuple(ways),
    )


def _what_is_missing(gpu: Gpu) -> str:
    if gpu.vendor is GpuVendor.NVIDIA:
        problem = gpu.problem or ""
        return "A newer GPU" if "GPU is too old" in problem else "A working NVIDIA driver"
    if gpu.vendor is GpuVendor.APPLE:
        return "A newer version of macOS"
    return "An NVIDIA GPU or Apple Silicon"
