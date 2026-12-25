"""Turns the end of a worker that said nothing into words a user can act on.

The log can hold text from the training data, so none of it is copied. Only known
patterns are looked for.
"""

from __future__ import annotations

import re
import signal
from pathlib import Path

LOG_BYTES = 64 * 1024

RESUME = "Resume the run. It goes on from its last checkpoint."

_KNOWN = (
    (
        re.compile(rb"CUDA out of memory|OutOfMemoryError|Insufficient Memory", re.I),
        "The GPU memory was not enough.",
        "Use smaller batches, shorter rows or 4-bit weights, then resume the run.",
    ),
    (
        re.compile(rb"No space left on device|not enough space on the disk", re.I),
        "The disk is full.",
        "Free some space, then resume the run.",
    ),
    (
        re.compile(rb"driver version is insufficient|driver on your system is too old", re.I),
        "The NVIDIA driver is too old for the training software.",
        "Update the driver, check the computer again in Compute, then resume the run.",
    ),
    (
        re.compile(rb"CUDA error|device-side assert|Xid|GPU is lost|unspecified launch", re.I),
        "The GPU reported an error.",
        "Restart the computer, then resume the run. If it happens again, check the GPU.",
    ),
    (
        re.compile(rb"ModuleNotFoundError|ImportError|cannot open shared object|DLL load failed"),
        "The training software is not complete.",
        "Open Compute, choose Add-on packs, then Repair. After that, resume the run.",
    ),
)


def explain(exit_code: int | None, log: Path) -> tuple[str, str]:
    """The reason and the next step."""
    tail = _tail(log)
    for pattern, reason, next_step in _KNOWN:
        if pattern.search(tail):
            return reason, next_step
    if exit_code in (-signal.SIGTERM, -9, 137):
        return (
            "The system or another program ended the training. Most often the memory was full.",
            "Close other programs, then resume the run. It goes on from its last checkpoint.",
        )
    code = "" if exit_code is None else f" (code {_code(exit_code)})"
    return (
        f"The training software ended without a reason{code}. Its log is in the folder of the run.",
        RESUME,
    )


def _code(exit_code: int) -> str:
    """Windows writes its codes as large numbers, which are known in hexadecimal."""
    return f"0x{exit_code & 0xFFFFFFFF:08X}" if exit_code > 255 else str(exit_code)


def _tail(log: Path) -> bytes:
    try:
        with log.open("rb") as file:
            size = file.seek(0, 2)
            file.seek(max(0, size - LOG_BYTES))
            return file.read()
    except OSError:
        return b""
