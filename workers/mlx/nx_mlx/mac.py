"""What macOS says about its memory."""

from __future__ import annotations

import ctypes
import sys
from enum import IntEnum


class Pressure(IntEnum):
    """The numbers of macOS: `NOTE_MEMORYSTATUS_PRESSURE_*` in its header sys/event.h."""

    NORMAL = 1
    WARNING = 2
    CRITICAL = 4


def memory_pressure() -> Pressure | None:
    """How much all apps together ask for. None when the system does not say.

    Activity Monitor shows the same as green, yellow and red. Reading it takes microseconds and
    needs no rights.
    """
    if sys.platform != "darwin":
        return None
    value = ctypes.c_int(0)
    size = ctypes.c_size_t(ctypes.sizeof(value))
    try:
        failed = ctypes.CDLL(None).sysctlbyname(
            b"kern.memorystatus_vm_pressure_level",
            ctypes.byref(value),
            ctypes.byref(size),
            None,
            ctypes.c_size_t(0),
        )
        return None if failed else Pressure(value.value)
    except (OSError, AttributeError, ValueError):
        return None
