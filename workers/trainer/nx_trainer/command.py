"""The command line, which is the same for each worker."""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable, Sequence
from pathlib import Path

from nx_trainer.environment import SETTINGS
from nx_trainer.session import Backend, run_worker


def run_command(
    program: str,
    version: str,
    make_backend: Callable[[], Backend],
    arguments: Sequence[str] | None = None,
) -> int:
    """`make_backend` imports the training library. It is called late, because the settings
    have to be there first, and because a missing library then ends the run with an event
    instead of a silent crash."""
    parser = argparse.ArgumentParser(prog=program, description="Trains one run.")
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--teacher-dir", type=Path, action="append", default=[])
    parser.add_argument("--version", action="version", version=version)
    options = parser.parse_args(arguments)
    os.environ.update(SETTINGS)
    return run_worker(
        options.run_dir.resolve(),
        options.model_dir.resolve(),
        make_backend,
        teacher_dirs=[folder.resolve() for folder in options.teacher_dir],
    )
