"""The program that "trains" in scenario 4: the fake worker of `training`, which writes made-up events and obeys pause
and cancel. `compute` starts it as a process of its own, like the real one."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from nx_engine.contracts.training import RunFolder, load_run_file
from nx_engine.fakes import training


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--speed", type=float, required=True)
    parser.add_argument("--crashes", default="", help="The ID of a model")
    parser.add_argument("--slow", default="", help="The ID of a model")
    options = parser.parse_args()
    model = load_run_file(RunFolder(options.run_dir).run_file).base_model.id
    scenario = "crashed" if model == options.crashes else "healthy"
    speed = options.speed / 5 if model == options.slow else options.speed
    return training.main(
        ["--run-dir", str(options.run_dir), "--speed", str(speed), "--scenario", scenario]
    )


if __name__ == "__main__":
    sys.exit(main())
