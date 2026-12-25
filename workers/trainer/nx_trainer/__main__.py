"""python -I -m nx_trainer --run-dir <run folder> --model-dir <base model folder>"""

from __future__ import annotations

import sys

from nx_trainer import __version__
from nx_trainer.command import run_command
from nx_trainer.session import Backend


def _torch_backend() -> Backend:
    from nx_trainer.torch_backend import TorchBackend

    return TorchBackend()


if __name__ == "__main__":
    sys.exit(run_command("nx_trainer", __version__, _torch_backend))
