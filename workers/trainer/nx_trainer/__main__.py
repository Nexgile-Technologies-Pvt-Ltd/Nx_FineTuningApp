"""python -I -m nx_trainer --run-dir <run folder> --model-dir <base model folder>"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from nx_trainer import __version__
from nx_trainer.environment import SETTINGS
from nx_trainer.session import Backend, run_worker


def _torch_backend() -> Backend:
    # Imported late, because the settings above have to be there first, and because a missing
    # library then ends the run with an event instead of a silent crash.
    from nx_trainer.torch_backend import TorchBackend

    return TorchBackend()


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nx_trainer", description="Trains one run.")
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--version", action="version", version=__version__)
    options = parser.parse_args(arguments)
    os.environ.update(SETTINGS)
    return run_worker(options.run_dir.resolve(), options.model_dir.resolve(), _torch_backend)


if __name__ == "__main__":
    sys.exit(main())
