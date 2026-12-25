"""Looks at a server with the same check as at this computer, and at who uses its GPUs."""

from __future__ import annotations

import csv
import threading
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from nx_engine.contracts.compute import Gpu, GpuVendor, Machine, OperatingSystem
from nx_engine.modules.compute.detect import detect
from nx_engine.modules.compute.memory import text
from nx_engine.modules.compute.servers.link import Link
from nx_engine.modules.compute.servers.place import Others
from nx_engine.modules.compute.system import Answer, Failure, System
from nx_engine.modules.compute.verdicts import choose_gpu

CHECK_SECONDS = 25.0
"""A driver on a server can need 10 seconds to answer when no program uses the GPU."""
IN_USE_BYTES = 500 * 1024**2
"""A GPU with less than this in use counts as free. A desktop or a monitoring program needs
some of it all the time (proposed)."""
OWN_SHARE = 0.02
"""How much of its memory the driver keeps for itself, at most (proposed)."""
OLD_LIBRARY = (2, 28)
"""PyTorch is built for the C library 2.28 or later (manylinux_2_28)."""


class ServerSystem(System):
    """Answers for a server what `System` answers for this computer."""

    def __init__(self, link: Link, *, time_limit: float = CHECK_SECONDS) -> None:
        super().__init__(time_limit=time_limit)
        self._link = link
        self._lock = threading.Lock()  # The check asks from two threads.

    def _ask(self, do: str, **values: Any) -> dict[str, Any]:
        with self._lock:
            return self._link.ask(do, **values)[0]

    @property
    def os(self) -> OperatingSystem:
        return OperatingSystem.LINUX

    def run(self, program: str, *arguments: str, timeout: float = 5.0) -> Answer:
        limit = min(max(timeout, 15.0), self.seconds_left())
        if limit <= 0:
            return Answer(failure=Failure.TIMEOUT)
        said = self._ask("run", command=[program, *arguments], seconds=limit)
        failure = said.get("failure")
        return Answer(str(said.get("output", "")), Failure(str(failure)) if failure else None)

    def find(self, program: str) -> str | None:
        found = self._ask("find", program=program)["path"]
        return str(found) if found else None

    def exists(self, path: str) -> bool:
        return bool(self._ask("exists", path=path)["exists"])

    def read(self, path: str) -> str | None:
        with self._lock:
            answer, data = self._link.ask("read", path=path)
        return data.decode("utf-8", "replace").strip() if answer["found"] else None

    def glob(self, pattern: str) -> list[str]:
        found = self._ask("glob", pattern=pattern)["paths"]
        return [str(path) for path in found]

    def variable(self, name: str) -> str | None:
        return None  # The variables of an SSH connection say nothing about the server.

    def version(self) -> str | None:
        for line in (self.read("/etc/os-release") or "").splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.partition("=")[2].strip("\"'") or None
        return None

    def architecture(self) -> str | None:
        return self._link.hello.architecture

    def cores(self) -> int | None:
        return self._link.hello.cores

    def disk(self, folder: Path) -> tuple[int, int] | None:
        """Of the drive with the folder of the app."""
        found = self._ask("disk")
        return int(found["total"]), int(found["free"])


@dataclass(frozen=True, slots=True, kw_only=True)
class Containers:
    """Whether the server can run containers. Runs do not need them; some companies do."""

    program: str | None = None
    """Docker or Podman, with its version."""
    can_use: bool = False
    """This user may start containers."""
    with_gpu: bool = False
    """The NVIDIA Container Toolkit is there."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Looked:
    machine: Machine
    containers: Containers
    notes: tuple[str, ...] = ()


def look(link: Link) -> Looked:
    system = ServerSystem(link)
    found = detect(system, Path())
    notes = [*found.notes, *_ends_programs(system, link.hello.user), *_old_library(system)]
    return Looked(machine=found.machine, containers=_containers(system), notes=tuple(notes))


def _containers(system: System) -> Containers:
    with_gpu = system.find("nvidia-ctk") is not None
    for program, name in (("docker", "Docker"), ("podman", "Podman")):
        if system.find(program) is None:
            continue
        # Asks the service too, which refuses a user without the right.
        answer = system.run(program, "version", "--format", "{{.Server.Version}}")
        if not answer.ok:
            answer = replace(system.run(program, "--version"), failure=Failure.FAILED)
        number = next((w.strip(",") for w in answer.output.split() if w[:1].isdigit()), "")
        return Containers(program=f"{name} {number}".strip(), can_use=answer.ok, with_gpu=with_gpu)
    return Containers(with_gpu=with_gpu)


def _ends_programs(system: System, user: str) -> list[str]:
    """Some servers end every program of a user who signs out, and with it the run.
    See https://www.freedesktop.org/software/systemd/man/latest/logind.conf.html."""
    answer = system.run(
        "busctl",
        *("get-property", "org.freedesktop.login1", "/org/freedesktop/login1"),
        *("org.freedesktop.login1.Manager", "KillUserProcesses"),
    )
    if answer.output != "b true" or system.exists(f"/var/lib/systemd/linger/{user}"):
        return []
    return [
        "This server ends all programs of a user who signs out, so a run ends when the "
        f"connection is lost. Ask its administrator to run “loginctl enable-linger {user}”."
    ]


def _old_library(system: System) -> list[str]:
    answer = system.run("getconf", "GNU_LIBC_VERSION")  # "glibc 2.35"
    numbers = answer.output.rpartition(" ")[2].split(".")
    if not answer.ok or not all(number.isdigit() for number in numbers[:2]):
        return ["The training software needs a Linux with the C library glibc, such as Ubuntu."]
    if tuple(map(int, numbers[:2])) < OLD_LIBRARY:
        return ["This Linux is too old for the training software. Ubuntu 20.04 or later works."]
    return []


# --- who uses the GPUs -----------------------------------------------------


def gpu_for_a_run(link: Link, wanted: str | None) -> tuple[Gpu | None, Others | None]:
    """The GPU that the user chose, or one that nobody uses. When others use it, their
    programs are named as far as the server shows them."""
    system = ServerSystem(link)
    machine = detect(system, Path()).machine
    cards = [gpu for gpu in machine.gpus if gpu.vendor is GpuVendor.NVIDIA and gpu.can_train]
    chosen = choose_gpu(replace(machine, gpus=tuple(cards)), wanted)
    if chosen is None:
        return None, None
    used = _in_use(system)
    if chosen.id != wanted and used.get(chosen.id, 0) > IN_USE_BYTES:
        # The estimate counted with the memory of the strongest one, so a smaller one is no
        # replacement.
        enough = (chosen.memory_total_bytes or 0) * 0.98
        free = (gpu for gpu in cards if used.get(gpu.id, 0) <= IN_USE_BYTES)
        chosen = next((gpu for gpu in free if (gpu.memory_total_bytes or 0) >= enough), chosen)
    if used.get(chosen.id, 0) <= IN_USE_BYTES:
        return chosen, None
    return chosen, Others(words=_who(system, link, chosen.id, used[chosen.id]))


def _in_use(system: ServerSystem) -> dict[str, int]:
    """What programs use on each GPU. The driver keeps some memory for itself, more than
    500 MB on a large GPU. So this is less than what is not free."""
    answer = system.run(
        "nvidia-smi", "--query-gpu=uuid,memory.used", "--format=csv,noheader,nounits"
    )
    rows = csv.reader(answer.output.splitlines() if answer.ok else [], skipinitialspace=True)
    return {row[0]: int(row[1]) * 1024**2 for row in rows if len(row) == 2 and row[1].isdigit()}


def _who(system: ServerSystem, link: Link, gpu_id: str, used: int) -> str:
    answer = system.run(
        "nvidia-smi",
        "--query-compute-apps=gpu_uuid,pid,used_memory,process_name",
        "--format=csv,noheader,nounits",
    )
    rows = csv.reader(answer.output.splitlines() if answer.ok else [], skipinitialspace=True)
    mine = [row for row in rows if len(row) == 4 and row[0] == gpu_id and row[1].isdigit()]
    owners = link.ask("owners", processes=[int(row[1]) for row in mine])[0]["owners"]
    names = [_program(row, owners) for row in mine]
    if not names:
        # In a container, or for a user without the right, the programs are not shown.
        return f"{text(used)} of its memory is in use"
    more = f" and {len(names) - 3} more" if len(names) > 3 else ""
    return ", ".join(names[:3]) + more


def _program(row: Sequence[str], owners: dict[str, str]) -> str:
    _, number, memory, path = row
    name = path.strip().rpartition("/")[2][:40] or "a program"
    owner = owners.get(number)
    size = f" with {text(int(memory) * 1024**2)}" if memory.strip().isdigit() else ""
    return f"{name}{f' of {owner}' if owner else ''}{size}"
