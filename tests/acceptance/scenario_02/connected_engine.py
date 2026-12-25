"""The engine of `connection.scenario.ts`: that of `engine.py`, with a cable to a made-up outside world, and with a clock
that can be wrong.

It takes the orders `cut`, `plug in`, `wrong clock` and `right clock` too. `NX_OUTSIDE` names the file for what it can do
and for the addresses of the outside world. Only Linux can do this. Elsewhere the engine starts without that world, and
its tests say “not run”.
"""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from importlib import import_module
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
WRONG = 1_546_300_800
"""The first second of 2019: what the clock of a computer may say when its battery is empty."""


def start_with_a_clock() -> None:
    """Start this program again with the clock of `clock.c`, when a C compiler is there."""
    compiler = shutil.which("cc")
    if sys.platform != "linux" or compiler is None or "NX_CLOCK" in os.environ:
        return
    folder = Path(tempfile.mkdtemp(prefix="nx-clock-"))
    library, seconds = folder / "clock.so", folder / "seconds"
    subprocess.run([compiler, "-shared", "-fPIC", "-o", library, HERE / "clock.c"], check=True)
    seconds.write_bytes(struct.pack("q", 0))
    clock = {"NX_CLOCK": str(seconds), "LD_PRELOAD": str(library)}
    os.execve(sys.executable, [sys.executable, *sys.argv], {**os.environ, **clock})


def set_clock(second: int | None) -> None:
    """None is the right time."""
    with Path(os.environ["NX_CLOCK"]).open("r+b") as file:
        file.write(struct.pack("q", 0))
        file.flush()
        file.seek(0)
        file.write(struct.pack("q", 0 if second is None else second - int(time.time())))


def outside() -> Mapping[str, Callable[[], None]]:
    # The files beside this one. Other folders have an `engine` too.
    engine: Any = import_module("engine")
    if sys.platform != "linux" or engine.networks():
        return {}
    outside: Any = import_module("outside")
    world = outside.Outside()
    world.tell(Path(os.environ["NX_OUTSIDE"]))
    orders = {"cut": world.cut, "plug in": outside.plug_in}
    if "NX_CLOCK" in os.environ:
        orders |= {
            "wrong clock": lambda: set_clock(WRONG),
            "right clock": lambda: set_clock(None),
        }
    return orders


if __name__ == "__main__":
    start_with_a_clock()
    begin: Any = import_module("engine")
    begin.main(outside)
