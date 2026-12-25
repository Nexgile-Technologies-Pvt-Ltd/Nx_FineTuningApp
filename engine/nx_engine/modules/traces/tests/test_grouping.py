"""Groups by meaning, on made-up questions with planted themes. The vectors in the file come from
the embedding model that the app uses, see docs/decisions/E09.4.md."""

from __future__ import annotations

import numpy as np
import pytest

from nx_engine.modules.traces.grouping import group, names_of, nearest, split
from nx_engine.modules.traces.tests.planted import landed_right, planted, vectors_of


@pytest.mark.parametrize(
    ("about", "least", "groups"),
    [
        # Measured: 105 of 110 and 74 of 80. The limits in the code were chosen with these two.
        ("insurance", 100, 6),
        ("work", 70, 5),
        # Measured: 68 of 86. Written after the limits were chosen.
        ("telephone", 63, 5),
        # Measured: 44 of 45. One theme has 40 of the 45 cases.
        ("shop", 42, 1),
    ],
)
def test_most_cases_land_in_their_theme(about: str, least: int, groups: int) -> None:
    rows = planted(about)
    found = group(vectors_of(rows))
    assert len(found.members) == groups
    assert landed_right(rows, found.members, found.others) >= least
    places = sorted([*(it for members in found.members for it in members), *found.others])
    assert places == list(range(len(rows))), "each case is in one place, and none is lost"


def test_the_same_cases_give_the_same_groups() -> None:
    rows = planted("insurance")
    first, again = group(vectors_of(rows)), group(vectors_of(rows))
    assert (first.members, first.others) == (again.members, again.others)
    # In another order, too.
    order = [(place * 37) % len(rows) for place in range(len(rows))]
    mixed = group(vectors_of([rows[place] for place in order]))
    assert {frozenset(it) for it in first.members} == {
        frozenset(order[place] for place in it) for it in mixed.members
    }


def test_names_say_what_a_group_is_about() -> None:
    rows = planted("insurance")
    texts = [row.question for row in rows]
    names = names_of(texts, group(vectors_of(rows)).members)
    assert names[1] == ("glass", "cover", "windscreen")
    assert "bike" in names[4] and "stolen" in names[4]
    assert names_of(["one", "two"], [[0, 1]]) == [()], "nothing that they share"


def test_a_large_theme_has_parts() -> None:
    rows = [row for row in planted("shop") if row.theme is not None]
    parts = split(vectors_of(rows))
    assert len(parts.members) >= 3
    assert all(len(it) < len(rows) / 2 for it in parts.members)
    names = names_of([row.question for row in rows], parts.members)
    assert any("label" in name for name in names)


def test_later_cases_go_to_the_theme_that_fits() -> None:
    known, known_right, new, new_right = 0, 0, 0, 0
    for about in ("insurance", "work", "telephone", "shop"):
        rows = planted(about)
        old = [row for place, row in enumerate(rows) if place % 3 != 1]
        found = group(vectors_of(old))
        themes = [old[places[0]].theme for places in found.members]
        said = nearest(vectors_of(rows[1::3]), found.shape)
        for place, row in zip(said, rows[1::3], strict=True):
            if row.theme in themes:
                known += 1
                known_right += place is not None and themes[place] == row.theme
            else:
                new += 1
                new_right += place is None
    assert known_right >= 0.75 * known
    assert new_right >= 0.7 * new
    nobody = vectors_of([]).reshape(0, 256)
    assert nearest(nobody, group(vectors_of(planted("shop"))).shape) == []


def test_cases_that_are_all_the_same_are_one_theme() -> None:
    same = np.tile(vectors_of(planted("shop")[:1]), (40, 1))
    found = group(same)
    assert [len(it) for it in found.members] == [40]
    assert split(same).members == (), "there is nothing in it to split"
    other = vectors_of(planted("work"))[:3]
    assert nearest(np.concatenate([same[:1], other]), found.shape) == [0, None, None, None]


def test_cases_without_a_theme_are_others() -> None:
    rows = [row for name in ("insurance", "work") for row in planted(name) if row.theme is None]
    found = group(vectors_of(rows))
    assert len(found.others) >= 0.6 * len(rows)
