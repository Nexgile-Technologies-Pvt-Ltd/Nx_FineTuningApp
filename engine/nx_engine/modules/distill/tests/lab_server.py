"""The engine for looking at the screens of a distillation: `distill` and `training` are real, and
every other module is a stand-in with made-up data. `apps/desktop/e2e/distill.browser.ts` starts
it, and you can too:

    uv run python -m nx_engine.modules.distill.tests.lab_server --data-dir <empty folder>

It speaks the same protocol as `python -m nx_engine`.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

from nx_engine import __main__ as engine
from nx_engine.core.modules import all_modules
from nx_engine.fakes import catalogue, curation, llm, pricing
from nx_engine.fakes.catalogue import OTHER_STUDENT_ID
from nx_engine.fakes.curation import FakeCuration
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.pricing import FakePricing

from .stand_ins import HOSTED_ID, catalogue_with_files, made_up_price, sample_passages

REAL = ("distill", "training")


def main() -> int:
    others = [module.name for module in all_modules() if module.name not in REAL]
    os.environ["NX_ALLOW_FAKES"] = "1"
    os.environ["NX_ENABLE_MODULES"] = ",".join(REAL)
    os.environ["NX_DISABLE_MODULES"] = ",".join(others)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        models = catalogue_with_files(Path(folder))
        models.approve(HOSTED_ID)
        models.block(OTHER_STUDENT_ID)
        # The registry looks these up by name when a module first asks for them.
        vars(catalogue)["FakeCatalogue"] = lambda: models
        vars(llm)["FakeLlm"] = lambda: FakeLlm(models)
        vars(pricing)["FakePricing"] = lambda: FakePricing(token_prices=[made_up_price()])
        vars(curation)["FakeCuration"] = lambda: FakeCuration(sample_passages())
        return engine.main()


if __name__ == "__main__":
    sys.exit(main())
