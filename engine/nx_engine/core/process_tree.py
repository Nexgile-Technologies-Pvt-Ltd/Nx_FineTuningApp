"""Ends a process with everything it started, on Windows, macOS and Linux.

A job gets the environment variable `NX_JOB_ID`, and everything it starts inherits it. So even a process that left
its group, or whose parent is gone, can be found.
"""

from __future__ import annotations

import contextlib
import ctypes
import logging
import os
import signal
import subprocess
import sys
from collections.abc import Iterable
from typing import Any

import psutil

log = logging.getLogger(__name__)

JOB_VARIABLE = "NX_JOB_ID"


class ProcessTree:
    """A process that was started by `start()`, and its children."""

    def __init__(self, process: subprocess.Popen[bytes], job_id: str) -> None:
        self.process = process
        self.job_id = job_id
        self._windows_job = _windows_job_for(process) if sys.platform == "win32" else None

    def kill(self) -> None:
        """End all of it now. It is fine when some or all of it is gone already."""
        if self._windows_job is not None:
            _kernel32().TerminateJobObject(self._windows_job, 1)
        else:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.process.pid, signal.SIGKILL)  # type: ignore[attr-defined, unused-ignore]
            kill_leftovers(self.job_id)
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.process.wait(5)

    def forget(self) -> None:
        """Free what the system keeps for a tree that has ended."""
        if self._windows_job is not None:
            _kernel32().CloseHandle(self._windows_job)
            self._windows_job = None


def start(command: list[str], job_id: str, *, folder: str) -> ProcessTree:
    """Start a process with pipes for its input, output and errors, in a group of its own.

    `folder` is its working folder, and the place for its temporary files.
    """
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=folder,
        env={
            **os.environ,
            **dict.fromkeys(("TMPDIR", "TEMP", "TMP"), folder),
            JOB_VARIABLE: job_id,
        },
        start_new_session=sys.platform != "win32",
        creationflags=(
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        ),
    )
    return ProcessTree(process, job_id)


def kill_leftovers(job_id: str) -> int:
    """End every process that belongs to a job, for example after the engine itself was killed."""
    found = []
    for process in psutil.process_iter():
        if process.pid == os.getpid():
            continue
        with contextlib.suppress(psutil.Error, OSError):
            if process.environ().get(JOB_VARIABLE) == job_id:
                found.append(process)
    _kill(found)
    return len(found)


def kill_children() -> None:
    """End everything that this process has started."""
    with contextlib.suppress(psutil.Error):
        _kill(psutil.Process().children(recursive=True))


def _kill(processes: Iterable[psutil.Process]) -> None:
    for process in processes:
        with contextlib.suppress(psutil.Error):
            process.kill()


# --- Windows ---------------------------------------------------------------------------------------------------
# A job object ends all of its processes when the last handle to it closes. The engine holds the only one, so
# nothing goes on when the engine crashes: https://learn.microsoft.com/windows/win32/procthread/job-objects


def _kernel32() -> Any:
    return ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined, unused-ignore]


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimits),
        ("IoInfo", ctypes.c_uint64 * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _windows_job_for(process: subprocess.Popen[bytes]) -> int | None:
    kill_on_close, extended = (
        0x2000,
        9,
    )  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, JobObjectExtendedLimitInformation
    kernel = _kernel32()
    kernel.CreateJobObjectW.restype = ctypes.c_void_p
    kernel.SetInformationJobObject.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    kernel.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    job = kernel.CreateJobObjectW(None, None)
    limits = _ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = kill_on_close
    done = kernel.SetInformationJobObject(
        job, extended, ctypes.byref(limits), ctypes.sizeof(limits)
    ) and kernel.AssignProcessToJobObject(job, int(process._handle))  # type: ignore[attr-defined, unused-ignore]
    if not done:
        code = ctypes.get_last_error()  # type: ignore[attr-defined, unused-ignore]
        log.warning(
            "Windows did not put job process %s into a job object: error %s", process.pid, code
        )
        kernel.CloseHandle(job)
        return None
    return int(job)
