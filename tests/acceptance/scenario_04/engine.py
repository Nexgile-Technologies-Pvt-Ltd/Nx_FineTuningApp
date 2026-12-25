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
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "api")]
live = importlib.import_module("live")
card = importlib.import_module("one_gpu")


def main() -> None:
    plan = card.Plan()
    with (
        tempfile.TemporaryDirectory(prefix="nx é ", ignore_cleanup_errors=True) as folder,
        # A computer that runs tests may have no secret store.
        patch.dict(os.environ, NX_TEST_SECRET_STORE=f"file:{Path(folder) / 'secrets.json'}"),
        card.one_gpu(Path(folder), plan),
        patch.object(live, "catalogue_with_files", card.models),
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
