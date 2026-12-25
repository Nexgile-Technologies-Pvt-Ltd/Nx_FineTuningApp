"""The engine of `on_the_processor.scenario.ts`: the real training program, on a computer without a graphics card.

`NX_TRAINER_PYTHON` names the Python of the training program, see README.md. Three tiny models with random weights take
the place of real ones. Everything else that has to do with training is real: the program, the queue, the estimate and
the measurement.
"""

from __future__ import annotations

import importlib
import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

from nx_engine import fakes
from nx_engine.contracts.compute import InstalledPack, PackKind
from nx_engine.fakes.catalogue import FakeCatalogue, make_model
from nx_engine.fakes.compute import laptop
from nx_engine.modules.compute import probe
from nx_engine.modules.compute.detect import Found
from nx_engine.modules.compute.packs.manager import Packs

HERE = Path(__file__).resolve().parent
TRAINER = HERE.parents[2] / "workers" / "trainer"
SAMPLE = HERE.parents[2] / "docs" / "api" / "examples" / "sample-claims.jsonl"
sys.path.insert(0, str(HERE))
PYTHON = os.environ.get("NX_TRAINER_PYTHON", "")

SIZES = {"Sample Mini A": (64, 400), "Sample Mini B": (96, 330), "Sample Mini C": (128, 300)}
"""Width and vocabulary. Each vocabulary cuts the text in another way."""


def models(folder: Path) -> FakeCatalogue:
    """Builds the models, all at the same time. That takes some seconds."""
    script = TRAINER / "tests" / "mini_model.py"
    building = []
    catalogue = FakeCatalogue([])
    for seed, (name, (width, vocabulary)) in enumerate(SIZES.items()):
        model_id = name.lower().replace(" ", "-")
        place = folder / model_id
        # Two layers with four small matrices each, and the table of the words, twice.
        parameters = 2 * (width * width * 6) + 2 * width * vocabulary
        numbers = [str(width), str(vocabulary), str(seed)]
        building.append(
            subprocess.Popen(
                [PYTHON, str(script), str(place), str(SAMPLE), *numbers],
                env=os.environ | {"PYTHONPATH": str(TRAINER)},
            )
        )
        catalogue.models[model_id] = make_model(model_id, name=name, parameters=parameters)
        catalogue.put_local_files(model_id, place)
    if any(process.wait(120) for process in building):
        raise SystemExit("The tiny models could not be built. The log says why.")
    return catalogue


@contextmanager
def processor(folder: Path, _: Any) -> Iterator[None]:
    def pack(_: Packs, kind: PackKind, version: str | None = None) -> InstalledPack:
        programs = {"python": Path(PYTHON)}
        return InstalledPack(kind=kind, version="sample", root=folder, programs=programs)

    catalogue = models(folder / "models") if PYTHON else FakeCatalogue([])
    with (
        patch.object(probe, "detect", lambda *_: Found(laptop())),
        patch.object(Packs, "require", pack),
        patch.object(fakes.catalogue, "FakeCatalogue", lambda: catalogue),
    ):
        yield


if __name__ == "__main__":
    importlib.import_module("engine").main(processor)
