"""The llama.cpp server: how to start it, and what a request for one adapter looks like.

It has all adapters of one base model in memory. Which of them is on is a field of each
request (docs/decisions/E15.6.md has the measurements behind the choices here).
"""

from __future__ import annotations

import re
import socket
from collections.abc import Sequence
from typing import Any

from nx_engine.contracts.serving import NotSupportedError, ServingError, StartFailedError
from nx_engine.modules.serving.door import HOST, Prepare
from nx_engine.modules.serving.engines import Load

PROGRAM = "llama-server"
KEY = "LLAMA_API_KEY"
"""The key goes through the environment. Other users could read the arguments."""


def arguments(load: Load, port: int) -> list[str]:
    """Adapters are named without a folder, because "," and ":" separate them there."""
    more: list[str] = []
    if load.adapters:
        # "Off" until a request asks for it. `--lora-init-without-apply` does not do that.
        more += ["--lora-scaled", ",".join(f"{a.path.name}:0.0" for a in load.adapters)]
    if not load.on_gpu:
        more += ["--device", "none"]
    elif load.device:
        more += ["--device", load.device]
    return [
        *("--host", HOST, "--port", str(port)),
        *("--no-slots", "--no-ui", "--offline"),
        "--jinja",
        *("-lv", "2"),  # Warnings and errors only. Prompts are never in this log.
        *("-m", load.model.path.name),
        *("-c", str(load.context_tokens * load.slots), "-np", str(load.slots)),
        *more,
    ]


def prepare(adapters: Sequence[str]) -> Prepare:
    """A request names every adapter. One that it leaves out would keep its default."""

    def with_adapter(body: dict[str, Any], adapter: str | None) -> dict[str, Any]:
        scales = [{"id": n, "scale": float(name == adapter)} for n, name in enumerate(adapters)]
        return {**body, "lora": scales}

    return with_adapter


PORT_TAKEN = re.compile(rb"couldn't bind HTTP server socket")

_MEMORY = re.compile(
    rb"failed to allocate|unable to allocate|out of (device )?memory|ErrorOutOfDeviceMemory"
    rb"|not enough (memory|space)|bad_alloc",
    re.I,
)
_LIBRARY = re.compile(rb"error while loading shared libraries: ([\w.+-]+)")
_OLD_SYSTEM = re.compile(rb"version `(GLIBC|GLIBCXX|CXXABI)_[\d.]+' not found")
_UNKNOWN = re.compile(rb"unknown (model architecture|pre-tokenizer type)", re.I)


def explain(exit_code: int | None, log: bytes) -> ServingError:
    """Why it did not start. Known patterns only: the log names files of the user."""
    if _MEMORY.search(log) or exit_code in (-9, 137):
        return StartFailedError(
            "The memory was not enough to load this model.",
            next_step="Close other programs or stop another model, then try again.",
        )
    if found := _LIBRARY.search(log):
        name = found[1].decode("ascii", "replace")
        return StartFailedError(
            f"This computer has no “{name}”, which the model server needs.",
            next_step=f"Ask your administrator to install the system package with {name}.",
        )
    if _OLD_SYSTEM.search(log):
        return StartFailedError(
            "This system is too old for the model server.",
            next_step="Use Ubuntu 22.04, Red Hat 10 or a newer system, or a GPU server.",
        )
    if _UNKNOWN.search(log):
        return NotSupportedError("The model server does not know this type of model.")
    return StartFailedError(f"The model server ended while it loaded the model (code {exit_code}).")


def free_port() -> int:
    """A port that is free now. Another program can still take it before the server does."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((HOST, 0))
        port: int = probe.getsockname()[1]
        return port


_DEVICE = re.compile(r"^\s+(\S+): (.+) \(\d+ MiB, \d+ MiB free\)$", re.M)


def find_device(listed: str, gpu_name: str) -> str | None:
    """The name that llama.cpp has for the GPU that the user chose, from `--list-devices`.
    None when it cannot be told apart from another one. The server then uses all of them."""
    fits = [m[1] for m in _DEVICE.finditer(listed) if m[2].strip().lower() == gpu_name.lower()]
    return fits[0] if len(fits) == 1 else None
