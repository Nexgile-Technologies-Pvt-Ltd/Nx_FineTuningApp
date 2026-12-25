"""The engine of scenario 4: `python engine.py`. `three_models.scenario.ts` starts it.

It is the real engine with a made-up graphics card, see `one_gpu.py`. It prints one line with its address, and then
takes orders, one on a line: `speed <seconds of a run in one second>` and `crashes <ID of a model>`, both for the runs
that start from then on. It stops when its standard input ends.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any
from unittest.mock import patch

from nx_engine.fakes import catalogue

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "api")]
live = importlib.import_module("live")
card = importlib.import_module("one_gpu")


def main(computer: Callable[[Path, Any], AbstractContextManager[None]] = card.one_gpu) -> None:
    """`computer` puts the made-up parts in their places."""
    plan = card.Plan()
    with (
        tempfile.TemporaryDirectory(prefix="nx é ", ignore_cleanup_errors=True) as folder,
        # A computer that runs tests may have no secret store.
        patch.dict(os.environ, NX_TEST_SECRET_STORE=f"file:{Path(folder) / 'secrets.json'}"),
        # `live` has a catalogue of its own, and this one has to win.
        patch.object(live, "catalogue_with_files", lambda _: catalogue.FakeCatalogue()),
        computer(Path(folder), plan),
        live.running(Path(folder), real={"compute"}) as engine,
    ):
        print(json.dumps({"url": engine.url, "token": engine.token}), flush=True)
        for line in sys.stdin:
            order, _, value = line.strip().partition(" ")
            if order == "speed":
                plan.speed = float(value)
            elif order == "crashes":
                plan.crashes = value
            print("done", flush=True)


if __name__ == "__main__":
    main()
