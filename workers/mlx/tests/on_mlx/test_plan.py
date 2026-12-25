"""Rows, sizes and learning rates of the steps. Needs no MLX."""

from __future__ import annotations

import pytest
from nx_engine.contracts.training import Settings
from nx_mlx.mac import memory_pressure
from nx_mlx.plan import filled, learning_rate, steps_of_epoch
from nx_trainer.rows import IGNORED, ChatRow


def rows(count: int) -> list[ChatRow]:
    return [ChatRow(f"r{i}", [i, i, i], [IGNORED, i, i]) for i in range(count)]


def ids(steps: list[list[list[ChatRow]]]) -> list[list[list[str]]]:
    return [[[row.row_id for row in batch] for batch in step] for step in steps]


def test_each_row_comes_once_in_an_epoch_and_the_last_step_can_be_smaller() -> None:
    settings = Settings(batch_size=2, gradient_accumulation=2)
    steps = ids(steps_of_epoch(rows(9), settings, "1/0/0"))
    assert [[len(batch) for batch in step] for step in steps] == [[2, 2], [2, 2], [1]]
    assert sorted(r for step in steps for batch in step for r in batch) == [
        f"r{i}" for i in range(9)
    ]


def test_the_order_is_mixed_differs_by_epoch_and_can_be_repeated() -> None:
    settings = Settings(batch_size=1, gradient_accumulation=1)
    first = ids(steps_of_epoch(rows(20), settings, "1/0/0"))
    assert first == ids(steps_of_epoch(rows(20), settings, "1/0/0"))
    assert first != ids(steps_of_epoch(rows(20), settings, "1/0/1"))
    assert first != [[[f"r{i}"]] for i in range(20)]


def test_filled_up_places_come_last_and_never_count() -> None:
    batch = [ChatRow("a", [5, 6, 7], [IGNORED, 6, 7]), ChatRow("b", [8] * 40, [8] * 40)]
    tokens, labels = filled(batch, padding=0, longest=2048)
    assert {len(row) for row in tokens + labels} == {64}  # the next multiple of 32
    assert tokens[0] == [5, 6, 7] + [0] * 61
    assert labels[0] == [IGNORED, 6, 7] + [IGNORED] * 61
    assert labels[1] == [8] * 40 + [IGNORED] * 24


def test_a_batch_is_never_wider_than_the_longest_row_allowed() -> None:
    tokens, _ = filled([ChatRow("a", [1] * 50, [1] * 50)], padding=0, longest=50)
    assert len(tokens[0]) == 50


@pytest.mark.parametrize(
    ("scheduler", "expected"),
    [
        ("linear", [0.0, 0.5, 1.0, 0.875, 0.75, 0.625, 0.5, 0.375, 0.25, 0.125]),
        ("constant", [0.0, 0.5] + [1.0] * 8),
        ("cosine", [0.0, 0.5, 1.0, 0.9619, 0.8536, 0.6913, 0.5, 0.3087, 0.1464, 0.0381]),
    ],
)
def test_learning_rates_with_a_warmup_of_two_steps(scheduler: str, expected: list[float]) -> None:
    settings = Settings(learning_rate=1.0, warmup_ratio=0.2, scheduler=scheduler)
    rates = [learning_rate(settings, step, 10) for step in range(1, 11)]
    assert rates == pytest.approx(expected, abs=1e-4)


def test_other_systems_say_nothing_about_memory_pressure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.platform", "linux")
    assert memory_pressure() is None
