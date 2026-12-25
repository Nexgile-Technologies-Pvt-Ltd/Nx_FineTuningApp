"""When a run stops early. No training library is needed here."""

from __future__ import annotations

import math

from nx_trainer.stopping import BestTracker


def follow(tracker: BestTracker, *losses: float) -> list[tuple[bool, int, bool]]:
    checks = [tracker.add(step, loss) for step, loss in enumerate(losses, start=1)]
    return [(check.best, check.without_improvement, check.stop) for check in checks]


def test_it_stops_after_that_many_checks_in_a_row_without_a_lower_loss() -> None:
    tracker = BestTracker(patience=2, min_change=0.0, enabled=True)
    assert follow(tracker, 1.0, 0.9, 0.95, 0.8, 0.8, 0.9) == [
        (True, 0, False),
        (True, 0, False),
        (False, 1, False),
        (True, 0, False),
        (False, 1, False),
        (False, 2, True),
    ]
    assert tracker.best_step == 4


def test_a_smaller_improvement_than_the_setting_does_not_count() -> None:
    tracker = BestTracker(patience=3, min_change=0.05, enabled=True)
    # Each check is a little better than the one before. Together they pass 0.05 at the third.
    assert follow(tracker, 1.0, 0.98, 0.96, 0.94, 0.93, 0.92, 0.91) == [
        (True, 0, False),
        (True, 1, False),
        (True, 2, False),
        (True, 0, False),
        (True, 1, False),
        (True, 2, False),
        (True, 3, True),
    ]
    assert tracker.best_step == 7, "the lowest loss is the best one, however small the step is"


def test_it_never_stops_when_it_is_turned_off() -> None:
    tracker = BestTracker(patience=1, min_change=0.0, enabled=False)
    assert follow(tracker, 1.0, 2.0, 3.0)[-1] == (False, 2, False)
    assert tracker.best_step == 1


def test_a_loss_that_is_not_a_number_is_no_improvement() -> None:
    tracker = BestTracker(patience=2, min_change=0.0, enabled=True)
    assert follow(tracker, math.nan, 1.0, math.nan, math.inf)[-1] == (False, 2, True)
    assert tracker.best_step == 2


def test_the_state_of_a_checkpoint_goes_on_where_it_was() -> None:
    tracker = BestTracker(patience=3, min_change=0.0, enabled=True)
    follow(tracker, 1.0, 1.1, 1.2)
    after = BestTracker(patience=3, min_change=0.0, enabled=True)
    after.restore(tracker.state())
    check = after.add(4, 1.3)
    assert (check.without_improvement, check.stop) == (3, True)
    assert after.best_step == 1
