"""Lets another system play the Linux server of the tests: `python pretend_linux.py -u -c CODE`.

The connection to it stays real. So on a Mac these tests show that its `ssh`, our keys and
our files work together. That a real server works, only the tests on Linux show."""

import builtins
import errno
import io
import os
import sys
from pathlib import Path
from typing import Any

import psutil

if sys.platform == "win32":
    sys.exit("Windows has no sessions and no fork.")

FILES = {
    "/etc/os-release": 'PRETTY_NAME="Made-up Linux"\n',
    "/proc/cpuinfo": "processor : 0\nmodel name : Sample Processor\nflags : fpu sse avx2\n",
    "/proc/meminfo": "MemTotal: 67108864 kB\nMemFree: 1000000 kB\nMemAvailable: 50331648 kB\n",
    "/proc/sys/kernel/random/boot_id": "made-up-start\n",
}
_SINCE = psutil.boot_time() if sys.platform == "linux" else 0
"""Linux counts from its start, and moves that when it sets its clock."""
_STATES = {psutil.STATUS_ZOMBIE: "Z", psutil.STATUS_DEAD: "X"}
_open, _listdir, _stat = builtins.open, os.listdir, os.stat


def _process(number: int, what: str) -> str:
    try:
        process = psutil.Process(number)
        if what == "status":
            return f"VmHWM: {process.memory_info().rss // 1024} kB\n"
        state = _STATES.get(process.status(), "S")
        started = round((process.create_time() - _SINCE) * 100)
        return f"{number} (sample) {state} 1 1 {os.getsid(number)} {'0 ' * 15}{started} 0\n"
    except (psutil.Error, ProcessLookupError, PermissionError):
        raise FileNotFoundError(errno.ENOENT, "It has ended", str(number)) from None


def _pretended(file: Any) -> str | None:
    if not isinstance(file, str) or not file.startswith(("/proc/", "/etc/os-release")):
        return None
    if file in FILES:
        return FILES[file]
    _, _, number, what = file.split("/", 3)
    return _process(int(number), what)


def _open_here(file: Any, mode: str = "r", *others: Any, **more: Any) -> Any:
    builtins.open = _open  # On Linux, `psutil` reads the real files.
    try:
        text = _pretended(file)
    finally:
        builtins.open = _open_here
    if text is None:
        return _open(file, mode, *others, **more)
    return io.BytesIO(text.encode()) if "b" in mode else io.StringIO(text)


def _listdir_here(path: Any = ".") -> list[Any]:
    return [str(number) for number in psutil.pids()] if path == "/proc" else _listdir(path)


def _stat_here(path: Any, *others: Any, **more: Any) -> Any:
    if isinstance(path, str) and path.startswith("/proc/"):
        path = Path.home()  # Every program that these tests ask for is one of this user.
    return _stat(path, *others, **more)


if __name__ == "__main__":
    code = sys.argv[sys.argv.index("-c") + 1]
    sys.platform = "linux"
    os.uname = lambda: os.uname_result(("Linux", "sample", "6.8.0", "#1", "x86_64"))
    builtins.open, os.listdir, os.stat = _open_here, _listdir_here, _stat_here
    exec(compile(code, "<string>", "exec"), {"__name__": "__main__"})
