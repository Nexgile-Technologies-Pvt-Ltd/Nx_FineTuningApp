"""How the engine and a job process talk: one message after the other, each a tuple.

From the job: `("beat", progress)`, `("call", number, packed function and arguments)`, and one last message:
`("done", result)`, `("stopped",)` or `("failed", error)`.

From the engine: first a `Start`, then `("result", number, packed value)`, `("error", number, error)`,
`("rows", number, packed list, whether it is the end)`, `("stop", "pause" | "cancel" | None)`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

from .bridge import pack, unpack
from .settings import Settings
from .workspace import Workspace

type Message = tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class Start:
    """What a job process needs to know first."""

    job_id: str
    kind: str
    module: str
    """The file with the handler."""
    payload: dict[str, Any]
    project_id: str | None
    attempt: int
    checkpoint: Any
    path: list[str]
    """Where Python looks for modules. Only tests have more places than the job process itself."""
    settings: Settings
    workspace: Workspace
    enabled: tuple[str, ...]
    folder: Path
    cipher: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class Progress:
    """How far a job is."""

    done: int
    total: int | None
    note: str | None


def send(stream: BinaryIO, message: Message | Start) -> None:
    """Write one message."""
    data = pack(message)
    stream.write(len(data).to_bytes(8, "big") + data)
    stream.flush()


def receive(stream: BinaryIO) -> Any | None:
    """Read one message. Returns None when the other side is gone."""
    size = stream.read(8)
    if len(size) < 8:
        return None
    length = int.from_bytes(size, "big")
    data = stream.read(length)
    return unpack(data) if len(data) == length else None
