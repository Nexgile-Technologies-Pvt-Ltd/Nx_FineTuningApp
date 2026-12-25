"""What a sample says about all rows."""

from __future__ import annotations

import pytest
from nx_engine.modules.datasets.shares import (
    FEWEST,
    WIDEST,
    Counted,
    enough,
    interval,
    simple,
    weighted,
)


def counted(rows: int, reviewed: int, accepted: int) -> Counted:
    return Counted(rows=rows, reviewed=reviewed, accepted=accepted)


def test_the_range_is_the_one_of_wilson() -> None:
    # Worked out by hand for 81 of 100: (0.81 + 0.019207) / 1.038415 and so on.
    low, high = interval(0.81, 100, 10**9)
    assert (round(low, 3), round(high, 3)) == (0.722, 0.875)
    # A sample of all rows leaves nothing open.
    assert interval(0.81, 100, 100) == (0.81, 0.81)
    # Many rows of a small set say more than the same number of a large one.
    assert interval(0.81, 100, 150)[0] > low
    assert interval(1.0, 5, 10**9)[1] == 1.0


@pytest.mark.parametrize("share", [0.5, 0.8, 0.95, 1.0])
@pytest.mark.parametrize("rows", [5, 40, 200, 100_000])
def test_enough_is_the_smallest_sample_that_says_something(share: float, rows: int) -> None:
    size = enough(share, rows)
    low, high = interval(share, size, rows)
    assert high - low <= 2 * WIDEST
    assert min(FEWEST, rows) <= size <= rows
    if size > min(FEWEST, rows):
        low, high = interval(share, size - 1, rows)
        assert high - low > 2 * WIDEST


def test_a_small_sample_says_how_many_are_missing() -> None:
    few = simple(counted(10_000, 10, 8))
    assert (few.share, few.reviewed + few.needed) == (0.8, enough(0.8, 10_000))
    assert simple(counted(10_000, 100, 80)).needed == 0
    nothing = simple(counted(10_000, 0, 0))
    assert (nothing.share, nothing.low, nothing.needed) == (None, None, enough(0.5, 10_000))
    # All five rows of a tiny set are enough.
    assert simple(counted(5, 3, 3)).needed == 2
    assert simple(counted(5, 5, 4)).needed == 0
    assert simple(counted(0, 0, 0)).needed == 0


def test_each_category_counts_as_much_as_it_has_rows() -> None:
    whole = weighted([counted(9_000, 50, 50), counted(1_000, 50, 0)])
    assert whole.share == pytest.approx(0.9)
    assert (whole.reviewed, whole.accepted, whole.rows) == (100, 50, 10_000)
    # The same 100 rows say less than 100 rows from everywhere.
    assert whole.low is not None and whole.high is not None
    alone = simple(counted(10_000, 100, 90))
    assert alone.low is not None and alone.high is not None
    assert whole.high - whole.low > alone.high - alone.low


def test_a_category_that_nobody_looked_at_leaves_the_whole_open() -> None:
    whole = weighted([counted(10, 5, 5), counted(10, 0, 0)])
    assert whole.share is None
    assert whole.needed > 0
