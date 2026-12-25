"""Which rows go into which step, and how large that step is. Needs no MLX.

Both follow Hugging Face, which the worker for NVIDIA GPUs uses, so that one run file means the
same on both. docs/decisions/E14.8.md names the places in its source.
"""

from __future__ import annotations

import math
import random
from collections.abc import Iterator, Sequence

from nx_engine.contracts.training import Scheduler, Settings
from nx_trainer.rows import IGNORED, ChatRow

type Batch = list[ChatRow]

WIDTH_STEP = 32
"""Batches are filled up to a multiple of this. MLX prepares its work again for each new size."""


def steps_of_epoch(rows: Sequence[ChatRow], settings: Settings, order: str) -> list[list[Batch]]:
    """The batches of each step. The same `order` always gives the same rows, so a resumed run
    goes on where it stopped."""
    mixed = list(rows)
    random.Random(order).shuffle(mixed)
    batches = list(_parts(mixed, settings.batch_size))
    return list(_parts(batches, settings.gradient_accumulation))


def _parts[T](items: list[T], size: int) -> Iterator[list[T]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def filled(batch: Batch, padding: int, longest: int) -> tuple[list[list[int]], list[list[int]]]:
    """Tokens and labels as two rectangles. What is filled up never counts in the loss, and
    comes last, so the tokens before it do not see it."""
    width = max(len(row.input_ids) for row in batch)
    width = min(math.ceil(width / WIDTH_STEP) * WIDTH_STEP, max(longest, width))
    ids = [row.input_ids + [padding] * (width - len(row.input_ids)) for row in batch]
    labels = [row.labels + [IGNORED] * (width - len(row.labels)) for row in batch]
    return ids, labels


def learning_rate(settings: Settings, step: int, total: int) -> float:
    """For the step with this number. The first one is 1."""
    done = step - 1
    warmup = math.ceil(settings.warmup_ratio * total)
    if done < warmup:
        return settings.learning_rate * done / warmup
    if settings.scheduler is Scheduler.CONSTANT:
        return settings.learning_rate
    share = (done - warmup) / max(1, total - warmup)
    if settings.scheduler is Scheduler.COSINE:
        return settings.learning_rate * 0.5 * (1 + math.cos(math.pi * share))
    return settings.learning_rate * (1 - share)
