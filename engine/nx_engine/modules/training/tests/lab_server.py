"""The engine for looking at the training screens: every other module is a stand-in, and the
fake worker writes the events. The Playwright test in `apps/desktop/e2e/training.browser.ts`
starts it, and you can too:

    uv run python -m nx_engine.modules.training.tests.lab_server --data-dir <empty folder>

Set `NX_SAMPLE_MAC=1` to see what the screens say on a Mac. It speaks the same protocol as `python -m nx_engine`.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

from nx_engine import __main__ as engine
from nx_engine.core.modules import all_modules
from nx_engine.fakes import catalogue, compute
from nx_engine.fakes.catalogue import OTHER_STUDENT_ID

from .worker_compute import WorkerCompute, catalogue_with_files, mac

SPEED = 200.0
"""Seconds of a run in one real second."""


def _compute() -> WorkerCompute:
    made = WorkerCompute(machine=mac() if os.environ.get("NX_SAMPLE_MAC") == "1" else None)
    made.speed = SPEED
    # One candidate fails, so that the page shows how the others go on.
    made.scenarios = {OTHER_STUDENT_ID: "out_of_memory"}
    return made


def main() -> int:
    others = [module.name for module in all_modules() if module.name != "training"]
    os.environ["NX_ALLOW_FAKES"] = "1"
    os.environ["NX_ENABLE_MODULES"] = "training"
    os.environ["NX_DISABLE_MODULES"] = ",".join(others)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        # The registry looks these up by name when a module first asks for them.
        vars(compute)["FakeCompute"] = _compute
        vars(catalogue)["FakeCatalogue"] = lambda: catalogue_with_files(Path(folder))
        return engine.main()


if __name__ == "__main__":
    sys.exit(main())
