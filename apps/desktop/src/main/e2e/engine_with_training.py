"""The real engine with one made-up graphics card, for tests of the app only.

The queue and the training screens are real. Projects, datasets and models are the sample data of the other modules, and
a program that writes made-up events trains, see `tests/acceptance/scenario_04/one_gpu.py`.
"""

import importlib
import os
import sys
import tempfile
from pathlib import Path

from nx_engine.__main__ import main
from nx_engine.core.modules import all_modules

REAL = {"compute", "desktop", "security", "training"}
CARD = Path(__file__).resolve().parents[5] / "tests" / "acceptance" / "scenario_04"

if __name__ == "__main__":
    os.environ["NX_ALLOW_FAKES"] = "1"
    os.environ["NX_ENABLE_MODULES"] = ",".join(sorted(REAL))
    os.environ["NX_DISABLE_MODULES"] = ",".join(
        module.name for module in all_modules() if module.name not in REAL
    )
    sys.path.insert(0, str(CARD))
    card = importlib.import_module("one_gpu")
    with (
        tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder,
        # The first and the last run take about three seconds, and the second one 16.
        card.one_gpu(Path(folder), card.Plan(speed=100.0, slow="sample/tiny-two")),
    ):
        code = main()
    sys.exit(code)
