"""Tiny models and run folders. MLX also works on the processor of a Linux computer, so these
tests need no Mac. They say nothing about its GPU."""

# MLX lives only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import os
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.training import Event, EventReader, RunFolder
from nx_trainer.testing import make_run_folder, sample_texts

from .mini_model import build

pytest.register_assert_rewrite(
    "nx_trainer.testing.checkpoints",
    "nx_trainer.testing.early_stop",
    "nx_trainer.testing.time_limit",
    "nx_trainer.testing.tuning",
)

# On the processor MLX starts a C++ compiler for each new step, which takes longer than all
# steps of a test. One test does it on purpose.
os.environ.setdefault("MLX_DISABLE_COMPILE", "1")


def _model(folders: pytest.TempPathFactory, name: str, bits: int) -> Path:
    pytest.importorskip(
        "mlx.core",
        reason="needs the environment of the worker: cd workers/mlx, uv run --extra cpu pytest",
    )
    folder = folders.mktemp("models") / name
    build(folder, sample_texts(), bits=bits)
    return folder


@pytest.fixture(scope="session")
def mini(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The folder of a random model with a chat template."""
    return _model(tmp_path_factory, "mini model ä", 16)


@pytest.fixture(scope="session")
def mini_4bit(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The same model as MLX-LM converts it to 4 bits."""
    return _model(tmp_path_factory, "mini model 4bit", 4)


@pytest.fixture
def tokenizer(mini: Path) -> Any:
    from transformers import AutoTokenizer

    return AutoTokenizer.from_pretrained(mini)


@pytest.fixture
def make_run(tmp_path: Path) -> Callable[..., RunFolder]:
    return partial(make_run_folder, tmp_path)


@pytest.fixture
def train(mini: Path) -> Callable[..., tuple[int, list[Event]]]:
    """Runs the worker in this process, and gives its exit code and all events so far."""
    from nx_mlx.mlx_backend import MlxBackend
    from nx_trainer.session import run_worker

    def run(folder: RunFolder, model: Path | None = None) -> tuple[int, list[Event]]:
        code = run_worker(folder.path, model or mini, MlxBackend)
        return code, EventReader(folder.events).read()

    return run
