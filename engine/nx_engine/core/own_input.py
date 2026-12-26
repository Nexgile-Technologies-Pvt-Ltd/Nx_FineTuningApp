"""Keeps the standard input of a program for the program itself.

A program that is started from here inherits our standard input, unless the caller says otherwise. That goes wrong
in two ways. The other program can read lines that were meant for us. And on Windows it can hang while it starts,
because a pipe there allows one operation at a time, and one of our threads waits for the next line the whole time:
https://bugs.python.org/issue34780 and https://devblogs.microsoft.com/oldnewthing/20111202-00/?p=8983

So the engine and its jobs keep a copy of the pipe that nobody inherits (https://peps.python.org/pep-0446/), and
everybody else gets an empty input. This also covers the programs that a library starts.
"""

from __future__ import annotations

import os
import sys
from typing import BinaryIO


def take() -> BinaryIO:
    """Return standard input for this program alone. Call it before anything reads from it."""
    own = os.fdopen(os.dup(0), "rb")
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, 0)
    os.close(nothing)
    if sys.platform == "win32":
        _tell_windows()
    return own


def _tell_windows() -> None:
    """Windows keeps its own note of what the standard input is. Python changes it only in console programs."""
    import ctypes
    import msvcrt

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined, unused-ignore]
    kernel32.SetStdHandle.argtypes = (ctypes.c_uint32, ctypes.c_void_p)
    handle = msvcrt.get_osfhandle(0)  # type: ignore[attr-defined, unused-ignore]
    if not kernel32.SetStdHandle(-10 & 0xFFFFFFFF, handle):  # STD_INPUT_HANDLE
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined, unused-ignore]
