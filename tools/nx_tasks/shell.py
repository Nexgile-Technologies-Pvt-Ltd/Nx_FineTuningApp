"""Starts other programs the same way on Windows, macOS and Linux."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / ".nx"
WINDOWS = os.name == "nt"


class TaskError(Exception):
    """Something the developer has to fix. Shown without a stack trace."""


class OutsideError(TaskError):
    """A service outside this repository failed, such as a package server. The code is not to blame."""


def say(text: str = "") -> None:
    """Print a line at once, also where the console cannot show every character."""
    encoding = sys.stdout.encoding or "utf-8"
    print(text.encode(encoding, "replace").decode(encoding), flush=True)


def python_files(folder: Path) -> Iterator[Path]:
    """Go through the Python files of this repository in a folder, without packages that were installed there."""
    for place, folders, files in os.walk(folder):
        folders[:] = sorted(
            name for name in folders if name not in (".venv", "node_modules", "__pycache__")
        )
        yield from (Path(place) / name for name in sorted(files) if name.endswith(".py"))


def find(program: str) -> str | None:
    """Return the full path of a program. On Windows this also finds `pnpm.cmd`."""
    return shutil.which(program)


def environment(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return the environment for a child process."""
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env.setdefault("PYTHONHASHSEED", "0")  # so that test processes agree on the order of sets
    if extra:
        env.update(extra)
    return env


def run(
    command: Sequence[str | Path],
    *,
    cwd: Path = ROOT,
    env: Mapping[str, str] | None = None,
    log: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a program to its end and return its output. Writes the output to `log` as well."""
    result = subprocess.run(
        [str(part) for part in command],
        cwd=cwd,
        env=environment(env),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if log:
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(result.stdout, encoding="utf-8")
    return result


def start(
    command: Sequence[str | Path], *, env: Mapping[str, str] | None = None, pipe: bool = False
) -> subprocess.Popen[str]:
    """Start a program in a process group of its own, so that `stop` ends its children too."""
    return subprocess.Popen(
        [str(part) for part in command],
        cwd=ROOT,
        env=environment(env),
        stdin=subprocess.PIPE if pipe else None,
        stdout=subprocess.PIPE if pipe else None,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=not WINDOWS,
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )


def stop(process: subprocess.Popen[str], *, grace: float = 5) -> None:
    """End a program and everything it started."""
    if process.poll() is None:
        if WINDOWS:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False
            )
        else:
            _signal_group(process, signal.SIGTERM)
    try:
        process.wait(grace)
    except subprocess.TimeoutExpired:
        if sys.platform == "win32":
            process.kill()
        else:
            _signal_group(process, signal.SIGKILL)
        process.wait(grace)


def _signal_group(process: subprocess.Popen[str], number: int) -> None:
    if sys.platform != "win32":  # it has no such groups
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, number)


def python_module(module: str, *args: str) -> list[str]:
    """Return the command that runs a Python module in this environment."""
    return [sys.executable, "-m", module, *args]


def pnpm() -> list[str]:
    """Return how to start pnpm. Falls back to npm, which every Node installation has."""
    if found := find("pnpm"):
        return [found]
    npm = find("npm")
    if not npm:
        raise TaskError(
            "Neither pnpm nor npm was found. Install Node.js from https://nodejs.org/en/download"
        )
    return [npm, "exec", "--yes", f"--package=pnpm@{pinned_pnpm()}", "--", "pnpm"]


def pinned_pnpm() -> str:
    """Return the pnpm version from `package.json`."""
    manager: str = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))["packageManager"]
    return manager.removeprefix("pnpm@")
