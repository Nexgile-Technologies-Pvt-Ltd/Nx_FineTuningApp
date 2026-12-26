"""The engine of scenario 7: `python engine.py`. `../support/own-engine.ts` starts it.

It is the real engine with the real registry, tests, router, gateway and serving. The training and
the program that answers for a model are stand-ins, because they need a graphics card, see
`tests/api/live.py` and `model_server.py`.

It prints one line with its address. Then it follows the orders on its standard input, answers each
with one line, and stops when the input ends:

    break v2      From now on the version v2 answers with an error. Also with any other name.
    mend v2       It works again.
    slow          Streamed answers take about three seconds.
    fast          They take no time.
    serve         The computer has no graphics card any more. Models then run on its processor.
    kill gateway  The gateway ends at once, as after a crash. The app starts it again.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
from dataclasses import replace
from itertools import count
from pathlib import Path
from typing import Any
from unittest.mock import patch

import psutil
from nx_engine.contracts.compute import Compute, ProbeReport
from nx_engine.core import own_input, registry
from nx_engine.fakes.catalogue import FakeCatalogue
from nx_engine.modules.router import service as router

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tests" / "api"))
live = importlib.import_module("live")

TOOLS = ROOT / "engine" / "nx_engine" / "modules" / "serving" / "tests" / "stand_in_tools.py"
PROGRAMS = {
    "python": [sys.executable, str(TOOLS)],
    "llama-quantize": [sys.executable, str(TOOLS)],
    "llama-server": [sys.executable, str(Path(__file__).with_name("model_server.py"))],
}
CONFIG = {
    "num_hidden_layers": 2,
    "hidden_size": 64,
    "num_attention_heads": 4,
    "max_position_embeddings": 1024,
}
LORA = {"peft_type": "LORA", "r": 16, "lora_alpha": 32, "bias": "none"}
numbers = count(1)
usual_catalogue = live.catalogue_with_files


class Computer(live.QuickCompute):  # type: ignore[misc, name-defined]
    """Trains at once, and has the stand-in for the model server. Models run on its processor."""

    def __init__(self) -> None:
        super().__init__()
        self.commands = PROGRAMS
        self.has_gpu = True

    def probe(self, *, refresh: bool = False) -> ProbeReport:
        found: ProbeReport = super().probe(refresh=refresh)
        if self.has_gpu:
            return found
        return replace(found, machine=replace(found.machine, gpus=()), chosen_gpu_id=None)


def weights(says: str) -> bytes:
    """A small file in the format safetensors, with words in place of numbers."""
    words = f" says: {says}".encode()
    names = {"sample": {"dtype": "U8", "shape": [len(words)], "data_offsets": [0, len(words)]}}
    header = json.dumps(names).encode()
    return len(header).to_bytes(8, "little") + header + words


def catalogue_with_files(folder: Path) -> FakeCatalogue:
    """The usual made-up models, with files that a model server could read."""
    made: FakeCatalogue = usual_catalogue(folder)
    for number, model_id in enumerate(made.models):
        place = folder / str(number)
        if not place.is_dir():
            continue  # a hosted model has no files
        (place / "model.safetensors").write_bytes(weights("base"))
        (place / "config.json").write_text(json.dumps(CONFIG), "utf-8")
        (place / "tokenizer.json").write_text("{}", "utf-8")
        made.put_local_files(model_id, place)
    return made


def leave_adapter(folder: Any, run_id: str) -> None:
    """The weights of the first run end with the name v1, those of the second one with v2."""
    place = folder.adapter / "stage-1"
    place.mkdir(parents=True, exist_ok=True)
    (place / "adapter_model.safetensors").write_bytes(weights(f"v{next(numbers)}"))
    (place / "adapter_config.json").write_text(json.dumps(LORA), "utf-8")
    (place / "nx_adapter.json").write_text('{"sample": true}', "utf-8")


def follow(order: str, wishes: Path) -> None:
    match order.split():
        case ["break", name]:
            (wishes / f"broken {name}").touch()
        case ["mend", name]:
            (wishes / f"broken {name}").unlink()
        case ["slow"]:
            (wishes / "slow").touch()
        case ["fast"]:
            (wishes / "slow").unlink()
        case ["kill", "gateway"]:
            link: Any = router._service and router._service._link
            process = psutil.Process(int(link.raw_status()["pid"]))
            process.kill()
            process.wait(timeout=10)
        case ["serve"]:
            registry.get(Compute).has_gpu = False  # type: ignore[attr-defined]
        case _:
            raise ValueError(f"Unknown order: {order}")


def main() -> None:
    orders = own_input.take()
    with tempfile.TemporaryDirectory(prefix="nx é ", ignore_cleanup_errors=True) as name:
        folder = Path(name)
        wishes = folder / "wishes"
        wishes.mkdir()
        with (
            # A computer that runs tests may have no secret store.
            patch.dict(
                os.environ,
                NX_TEST_SECRET_STORE=f"file:{folder / 'secrets.json'}",
                NX_SCENARIO_7=str(wishes),
            ),
            patch.object(live, "QuickCompute", Computer),
            patch.object(live, "_leave_adapter", leave_adapter),
            patch.object(live, "catalogue_with_files", catalogue_with_files),
            live.running(folder, real={"serving", "router"}) as engine,
        ):
            print(json.dumps({"url": engine.url, "token": engine.token}), flush=True)
            for order in orders:
                follow(order.decode().strip(), wishes)
                print("done", flush=True)


if __name__ == "__main__":
    main()
