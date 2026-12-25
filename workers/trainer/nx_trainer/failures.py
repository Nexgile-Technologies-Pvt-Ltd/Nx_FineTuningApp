"""How a worker says that it cannot go on."""

from __future__ import annotations

import errno

from nx_engine.contracts.training import Settings, Stage


class WorkerFailure(Exception):
    """Ends the run with a reason that a user can act on."""

    def __init__(self, code: str, message: str, next_step: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.next_step = next_step


class RunPaused(Exception):
    """Ends the process and keeps the run. It can go on from its last checkpoint."""

    def __init__(self, code: str, message: str, next_step: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.next_step = next_step


def out_of_memory(stage: Stage, weights_bits: int, device: str) -> WorkerFailure:
    """Names the smallest change that helps, in the order that costs the least quality."""
    settings: Settings = stage.settings
    if settings.batch_size > 1:
        batch = settings.batch_size // 2
        steps = settings.gradient_accumulation * 2
        change = (
            f"Set the batch size from {settings.batch_size} to {batch}, and gradient "
            f"accumulation from {settings.gradient_accumulation} to {steps}. Each step then "
            "still sees as many rows."
        )
    elif not settings.gradient_checkpointing:
        change = "Turn gradient checkpointing on. It needs less memory and more time."
    elif stage.teacher is not None and stage.teacher.weights_bits != 4:
        change = "Load the teacher in 4 bits. Its answers change a little."
    elif weights_bits == 16:
        change = "Load the base weights in 8 or 4 bits instead of 16."
    elif weights_bits == 8:
        change = "Load the base weights in 4 bits instead of 8."
    elif settings.max_length > 512:
        change = (
            f"Set the longest row from {settings.max_length} to {settings.max_length // 2} "
            "tokens. Longer rows are then cut."
        )
    else:
        change = "Choose a smaller base model, or a GPU with more memory."
    return WorkerFailure(
        "out_of_memory",
        f"{device} ran out of memory. The run stopped and was not tried again.",
        change,
    )


def is_disk_full(error: BaseException) -> bool:
    """Also finds it behind the errors that safetensors and PyTorch wrap around it."""
    seen: BaseException | None = error
    while seen is not None:
        if isinstance(seen, OSError) and seen.errno in (errno.ENOSPC, errno.EDQUOT):
            return True
        text = str(seen).lower()
        if "no space left" in text or "disk full" in text or "os error 28" in text:
            return True
        seen = seen.__cause__ or seen.__context__
    return False
