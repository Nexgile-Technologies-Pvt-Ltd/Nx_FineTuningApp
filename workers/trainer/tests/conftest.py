"""A model and rows for the tests. Everything here is made up and proves only that the code works.

`mini` is built on the spot with random weights and a vocabulary of a few hundred tokens. It is
small enough to learn a handful of sentences by heart in seconds, and needs no network. The
tests that use it say nothing about the quality of any real model.
"""

# The training libraries live only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

from collections.abc import Callable, Sequence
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


@pytest.fixture(scope="session")
def mini(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The folder of a random model with a chat template."""
    pytest.importorskip(
        "torch",
        reason="needs the environment of the worker: cd workers/trainer, uv run --extra cpu pytest",
    )
    folder = tmp_path_factory.mktemp("models") / "mini model ä"
    build(folder, sample_texts())
    return folder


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
    from nx_trainer.session import run_worker
    from nx_trainer.torch_backend import TorchBackend

    def run(
        folder: RunFolder, model: Path | None = None, teachers: Sequence[Path] = ()
    ) -> tuple[int, list[Event]]:
        code = run_worker(folder.path, model or mini, TorchBackend, teacher_dirs=teachers)
        return code, EventReader(folder.events).read()

    return run
