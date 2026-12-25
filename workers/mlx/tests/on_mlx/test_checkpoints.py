"""Pausing, resuming, forking and time limits with MLX. The tests are those that both workers share."""

from __future__ import annotations

from typing import Any

import pytest
from nx_trainer.testing.checkpoints import *  # noqa: F403
from nx_trainer.testing.checkpoints import Rows, Worker
from nx_trainer.testing.time_limit import *  # noqa: F403


@pytest.fixture
def worker(mini: Any) -> Worker:
    from nx_mlx.mlx_backend import MlxStage

    def record_rows(patch: pytest.MonkeyPatch, rows: Rows) -> None:
        before = MlxStage._step

        def step(self: Any, steps: Any, batches: Any, rate: float) -> Any:
            rows.extend(tuple(row.input_ids) for batch in batches for row in batch)
            return before(self, steps, batches, rate)

        patch.setattr(MlxStage, "_step", step)

    return Worker(module="nx_mlx", stage=MlxStage, record_rows=record_rows)
