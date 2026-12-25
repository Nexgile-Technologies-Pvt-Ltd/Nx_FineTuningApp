"""python -I -m nx_mlx --run-dir <run folder> --model-dir <base model folder>"""

from __future__ import annotations

import sys

from nx_trainer.command import run_command
from nx_trainer.session import Backend

from nx_mlx import __version__


def _mlx_backend() -> Backend:
    from nx_mlx.mlx_backend import MlxBackend

    return MlxBackend()


if __name__ == "__main__":
    sys.exit(run_command("nx_mlx", __version__, _mlx_backend))
