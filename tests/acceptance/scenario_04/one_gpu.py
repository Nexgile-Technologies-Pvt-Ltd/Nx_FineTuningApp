"""One made-up graphics card for the real queue, the real estimate and the real block.

`compute` and `training` are the real modules. Four things are made up, because no computer that runs tests has a
graphics card: the card itself, the models, the add-on pack, and the program that trains (`worker.py`).

`engine.py` uses this for scenario 4. `apps/desktop/src/main/e2e/training.spec.ts` uses it with the desktop app.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from unittest.mock import patch

from nx_engine import fakes
from nx_engine.contracts.compute import InstalledPack, PackKind, PackState, PackStatus
from nx_engine.fakes.catalogue import FakeCatalogue, make_model
from nx_engine.fakes.compute import workstation
from nx_engine.modules.compute import probe
from nx_engine.modules.compute.detect import Found
from nx_engine.modules.compute.packs.manager import Packs
from nx_engine.modules.compute.runs import places

WORKER = Path(__file__).with_name("worker.py")
MODELS = {
    "sample/tiny-one": ("Sample Tiny One 1B", 1_000_000_000),
    "sample/tiny-two": ("Sample Tiny Two 2B", 2_000_000_000),
    "sample/tiny-three": ("Sample Tiny Three 3B", 3_000_000_000),
    "sample/far-too-large": ("Sample Far Too Large 120B", 120_000_000_000),
}


@dataclass
class Plan:
    """How the made-up training goes, for the runs that start from now on."""

    speed: float = 200.0
    """Seconds of a run in one real second."""
    crashes: str = ""
    """The ID of a model. Its training ends halfway without a word."""
    slow: str = ""
    """The ID of a model that takes five times as long."""


@contextmanager
def one_gpu(folder: Path, plan: Plan) -> Iterator[None]:
    def pack(_: Packs, kind: PackKind, version: str | None = None) -> InstalledPack:
        return InstalledPack(
            kind=kind, version="sample", root=folder, programs={"python": Path(sys.executable)}
        )

    status = Packs.status

    def installed(packs: Packs, kind: PackKind) -> PackStatus:
        ready = replace(status(packs, kind), state=PackState.READY, reason=None, next_step=None)
        return replace(ready, installed_versions=("sample",))

    def command(_: InstalledPack, job: places.Job) -> Sequence[str]:
        python = [sys.executable, "-X", "utf8", str(WORKER), "--run-dir", str(job.run_dir)]
        planned = ["--speed", str(plan.speed), "--crashes", plan.crashes, "--slow", plan.slow]
        return [*python, *planned]

    catalogue = models(folder / "models")
    with (
        patch.object(probe, "detect", lambda *_: Found(workstation())),
        patch.object(Packs, "require", pack),
        patch.object(Packs, "status", installed),
        patch.object(places, "_command", command),
        patch.object(fakes.catalogue, "FakeCatalogue", lambda: catalogue),
    ):
        yield


def models(folder: Path) -> FakeCatalogue:
    """The models above, as if somebody had downloaded all of them."""
    catalogue = FakeCatalogue(
        [make_model(key, name=name, parameters=size) for key, (name, size) in MODELS.items()]
    )
    for number, model_id in enumerate(catalogue.models):
        place = folder / str(number)
        place.mkdir(parents=True, exist_ok=True)
        (place / "model.safetensors").write_bytes(b"sample")
        catalogue.put_local_files(model_id, place)
    return catalogue
