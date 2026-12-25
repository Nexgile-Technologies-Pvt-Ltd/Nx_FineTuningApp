"""The only place where the check touches the computer.

`System` reads files, runs small programs and asks the operating system. The tests
replace it with recorded answers. Nothing here needs a network connection or
administrator rights, and everything ends when the time is up.
"""

from __future__ import annotations

import ctypes
import glob as globbing
import importlib
import os
import platform
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from nx_engine.contracts.compute import OperatingSystem


class Failure(StrEnum):
    MISSING = "missing"
    """The program is not on this computer."""
    TIMEOUT = "timeout"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class Answer:
    """What a program said."""

    output: str = ""
    failure: Failure | None = None

    @property
    def ok(self) -> bool:
        return self.failure is None


class System:
    """This computer, now. One object is used for one check."""

    def __init__(self, *, time_limit: float = 9.0) -> None:
        self._ends = time.monotonic() + time_limit

    @property
    def os(self) -> OperatingSystem:
        if sys.platform == "win32":
            return OperatingSystem.WINDOWS
        if sys.platform == "darwin":
            return OperatingSystem.MACOS
        if sys.platform.startswith("linux"):
            return OperatingSystem.LINUX
        return OperatingSystem.OTHER

    def seconds_left(self) -> float:
        return max(self._ends - time.monotonic(), 0.0)

    def run(self, program: str, *arguments: str, timeout: float = 5.0) -> Answer:
        """Run a program without a window and return what it printed."""
        limit = min(timeout, self.seconds_left())
        if limit <= 0:
            return Answer(failure=Failure.TIMEOUT)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            done = subprocess.run(
                [program, *arguments],
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=limit,
                check=False,
                creationflags=flags,
                env={**os.environ, "LC_ALL": "C"},
            )
        except subprocess.TimeoutExpired:
            return Answer(failure=Failure.TIMEOUT)
        except FileNotFoundError:
            return Answer(failure=Failure.MISSING)
        except OSError:
            return Answer(failure=Failure.FAILED)
        output = done.stdout.decode("utf-8", errors="replace")
        if done.returncode != 0:
            output += done.stderr.decode("utf-8", errors="replace")
            return Answer(output.strip(), Failure.FAILED)
        return Answer(output.strip())

    def find(self, program: str) -> str | None:
        return shutil.which(program)

    def exists(self, path: str) -> bool:
        return Path(path).exists()

    def read(self, path: str) -> str | None:
        try:
            return Path(path).read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return None

    def glob(self, pattern: str) -> list[str]:
        return sorted(globbing.glob(pattern))

    def variable(self, name: str) -> str | None:
        return os.environ.get(name)

    def version(self) -> str | None:
        """The version of the operating system, as its makers write it."""
        if self.os is OperatingSystem.MACOS:
            return platform.mac_ver()[0] or None
        if self.os is OperatingSystem.LINUX:
            try:
                return platform.freedesktop_os_release().get("PRETTY_NAME")
            except OSError:
                return None
        return platform.version() or None

    def architecture(self) -> str | None:
        return platform.machine() or None

    def cores(self) -> int | None:
        return os.cpu_count()

    def disk(self, folder: Path) -> tuple[int, int] | None:
        """Total and free bytes of the drive that holds `folder`."""
        for place in (folder, *folder.parents):
            try:
                usage = shutil.disk_usage(place)
            except OSError:
                continue
            return usage.total, usage.free
        return None

    # Windows only. Elsewhere they return None.

    def windows_memory(self) -> tuple[int, int] | None:
        """Total and free bytes, from GlobalMemoryStatusEx."""
        library: Any = getattr(ctypes, "windll", None)
        if library is None:
            return None
        status = _MemoryStatus()
        status.length = ctypes.sizeof(_MemoryStatus)
        if not library.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        return int(status.total), int(status.available)

    def windows_remote(self) -> bool | None:
        """True inside a remote desktop session, from GetSystemMetrics(SM_REMOTESESSION)."""
        library: Any = getattr(ctypes, "windll", None)
        return None if library is None else bool(library.user32.GetSystemMetrics(0x1000))

    def windows_registry(self, key: str, value: str) -> str | None:
        """One text value under HKEY_LOCAL_MACHINE."""
        if self.os is not OperatingSystem.WINDOWS:
            return None
        registry: Any = importlib.import_module("winreg")
        try:
            with registry.OpenKey(registry.HKEY_LOCAL_MACHINE, key) as opened:
                return str(registry.QueryValueEx(opened, value)[0])
        except OSError:
            return None


class _MemoryStatus(ctypes.Structure):
    """MEMORYSTATUSEX, from the documentation of GlobalMemoryStatusEx."""

    _fields_ = (
        ("length", ctypes.c_uint32),
        ("load", ctypes.c_uint32),
        ("total", ctypes.c_uint64),
        ("available", ctypes.c_uint64),
        ("total_page_file", ctypes.c_uint64),
        ("available_page_file", ctypes.c_uint64),
        ("total_virtual", ctypes.c_uint64),
        ("available_virtual", ctypes.c_uint64),
        ("available_extended", ctypes.c_uint64),
    )
