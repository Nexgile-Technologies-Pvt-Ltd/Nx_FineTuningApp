"""Starts a worker so that it outlives the app, finds it again, and ends it with
everything it has started. The same code on Windows, macOS and Linux."""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

import psutil

_KEEP = frozenset(
    {
        "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "TZ", "TMPDIR",
        "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP",
        "USERNAME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
        "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "COMMONPROGRAMFILES",
        "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "PROCESSOR_IDENTIFIER", "OS",
    }
)  # fmt: skip
"""What a program needs from the system. Everything else stays out: tokens and keys, and
settings that lead to the user's own Python or GPU libraries."""


LOOK_FOR_HELPERS_EVERY = 20
"""Looks between two searches for child processes, because a search reads every process."""


def clean_environment(
    extra: Mapping[str, str], source: Mapping[str, str] = os.environ
) -> dict[str, str]:
    kept = {
        name: value
        for name, value in source.items()
        if name.upper() in _KEEP or name.upper().startswith("LC_")
    }
    return kept | dict(extra)


def system_path(first: Path) -> list[str]:
    """The folder of the pack first, then only the system's own folders. The user's own
    Python and GPU tools must not be found by chance."""
    if os.name == "nt":
        root = os.environ.get("SYSTEMROOT", r"C:\Windows")
        system = [rf"{root}\System32", root]
    else:
        system = ["/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    return [str(first), *system]


class Worker:
    """One process with its children. `key` finds it again after a restart of the app."""

    def __init__(self, process: psutil.Process, child: subprocess.Popen[bytes] | None) -> None:
        self._process = process
        self._child = child
        self._helpers: list[psutil.Process] = []
        self._looks = 0

    @property
    def key(self) -> str:
        """The number of a process is used again later. With its start time it is unique."""
        return f"{self._process.pid}:{self._process.create_time():.3f}"

    @property
    def is_connected(self) -> bool:
        return True

    @property
    def where(self) -> None:
        return None

    @property
    def step(self) -> None:
        return None

    @property
    def waiting(self) -> None:
        return None

    @property
    def ending(self) -> None:
        return None

    def leave(self) -> None:
        pass

    def memory_bytes(self) -> int | None:
        """The most memory that the process has had. A Mac says only what it has now."""
        try:
            if sys.platform == "linux":
                status = Path(f"/proc/{self._process.pid}/status").read_text("ascii", "replace")
                found = re.search(r"^VmHWM:\s+(\d+) kB", status, re.MULTILINE)
                return int(found[1]) * 1024 if found else None
            memory = self._process.memory_info()
            return int(getattr(memory, "peak_wset", memory.rss))
        except (OSError, psutil.Error):
            return None

    @classmethod
    def start(
        cls, command: Sequence[str], *, folder: Path, environment: Mapping[str, str], log: Path
    ) -> Worker:
        """Raises OSError when the program cannot be started."""
        flags = 0
        if sys.platform == "win32":
            flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        with log.open("ab") as output:
            child = subprocess.Popen(
                command,
                cwd=folder,
                env=dict(environment),
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                creationflags=flags,
                # A group of its own, so that Ctrl+C in a terminal does not reach it.
                start_new_session=sys.platform != "win32",
            )
        return cls(psutil.Process(child.pid), child)

    @classmethod
    def find(cls, key: str | None) -> Worker | None:
        """The process that is still running from before, or None."""
        try:
            number, started = (key or "").split(":")
            process = psutil.Process(int(number))
            # Linux counts the start time from the boot, which can move by some milliseconds.
            same = abs(process.create_time() - float(started)) < 1.0
            if same and process.status() != psutil.STATUS_ZOMBIE:
                return cls(process, None)
        except (ValueError, psutil.Error):
            pass
        return None

    def is_running(self) -> bool:
        if self._looks % LOOK_FOR_HELPERS_EVERY == 0:
            self._helpers = self._children() or self._helpers
        self._looks += 1
        if self._child is not None:
            return self._child.poll() is None
        try:
            return self._process.is_running() and self._process.status() != psutil.STATUS_ZOMBIE
        except psutil.Error:
            return False

    @property
    def exit_code(self) -> int | None:
        """None while it runs, and when it was not started by this start of the app."""
        return self._child.poll() if self._child is not None else None

    def end(self, *, wait: float = 10.0) -> bool:
        """End it and everything it has started, at once. True when all of it is gone.
        Also works after the worker itself is gone, for helpers that it left behind."""
        # The parent first, so that it cannot start another child.
        family = [self._process, *(self._children() or self._helpers)]
        for process in family:
            # psutil compares the start time, so it never ends a new process with an old number.
            with contextlib.suppress(psutil.Error):
                process.kill()
        if self._child is not None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                self._child.wait(timeout=wait)
        _, left = psutil.wait_procs(family, timeout=wait)
        return not left

    def _children(self) -> list[psutil.Process]:
        try:
            return self._process.children(recursive=True)
        except psutil.Error:
            return []
