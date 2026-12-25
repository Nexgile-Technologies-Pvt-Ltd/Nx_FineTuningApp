"""The time that is left. Needs no training library."""

from __future__ import annotations

import pytest
from nx_trainer.pace import Pace


def test_nothing_is_said_about_the_first_steps() -> None:
    pace = Pace()
    pace.step(9.0)
    pace.step(1.0)
    assert pace.left(10, 0) is None
    pace.step(1.0)
    assert pace.left(10, 0) == 10.0, "the first step, which is always slow, does not count"


def test_the_time_left_grows_when_a_computer_gets_hot_and_slows_down() -> None:
    pace = Pace()
    for _ in range(40):
        pace.step(1.0)
    assert pace.left(100, 0) == 100.0
    for _ in range(5):
        pace.step(3.0)
    assert pace.left(95, 0) == pytest.approx(95 * 1.5)
    for _ in range(15):
        pace.step(3.0)
    assert pace.left(80, 0) == 240.0, "only the last 20 steps count"


def test_checks_and_later_stages_take_time_too() -> None:
    pace = Pace()
    for _ in range(5):
        pace.step(2.0)
    pace.check(10.0)
    assert pace.left(10, 3, later_steps=5) == 2 * 15 + 3 * 10
