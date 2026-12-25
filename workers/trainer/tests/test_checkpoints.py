"""Pausing, resuming, forking and time limits with TRL. The tests are those that both workers share."""

from __future__ import annotations

from typing import Any

import pytest
from nx_trainer.testing.checkpoints import *  # noqa: F403
from nx_trainer.testing.checkpoints import Rows, Worker
from nx_trainer.testing.time_limit import *  # noqa: F403


@pytest.fixture
def worker(mini: Any) -> Worker:
    from nx_trainer.torch_backend import TorchStage
    from nx_trainer.trainers import WatchedSFTTrainer

    def record_rows(patch: pytest.MonkeyPatch, rows: Rows) -> None:
        before = WatchedSFTTrainer.training_step

        def step(self: Any, model: Any, inputs: Any, *more: Any, **named: Any) -> Any:
            for ids, mask in zip(inputs["input_ids"], inputs["attention_mask"], strict=True):
                rows.append(tuple(ids[mask.bool()].tolist()))
            return before(self, model, inputs, *more, **named)

        patch.setattr(WatchedSFTTrainer, "training_step", step)

    return Worker(module="nx_trainer", stage=TorchStage, record_rows=record_rows)
