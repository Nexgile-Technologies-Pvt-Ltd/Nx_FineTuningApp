"""The comparison of two versions (E11.1).

The property test compares the database's answer with a simple version in Python.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from nx_engine.contracts.datasets import (
    DatasetRow,
    Message,
    NewRow,
    RowKind,
    RowOrigin,
    Split,
)
from nx_engine.modules.datasets.compare import Change
from nx_engine.modules.datasets.comparisons import Comparison, ComparisonNotFoundError
from nx_engine.modules.datasets.service import LeftOutReason
from nx_engine.modules.datasets.tests.conftest import World

PROJECT = "01900000-0000-7000-8000-000000000001"


@dataclass(frozen=True)
class Item:
    text: int
    split: Split


def row(item: Item) -> NewRow:
    return NewRow(
        kind=RowKind.CHAT,
        messages=(
            Message(role="user", content=f"Question {item.text}?"),
            Message(role="assistant", content="Yes."),
        ),
        origin=RowOrigin.IMPORT,
        split=item.split,
    )


# Few different texts on purpose, so that copies and matches are common.
items = st.lists(
    st.builds(Item, text=st.integers(0, 5), split=st.sampled_from([Split.TRAIN, Split.VALIDATION])),
    max_size=7,
)


@dataclass(frozen=True)
class Plan:
    old: list[Item]
    edits: dict[int, int]
    left_out: set[int]
    added: list[Item]
    from_parent: bool


plans = st.builds(
    Plan,
    old=items,
    edits=st.dictionaries(st.integers(0, 6), st.integers(0, 8), max_size=3),
    left_out=st.sets(st.integers(0, 6), max_size=3),
    added=items,
    from_parent=st.booleans(),
)


def expected(old: list[DatasetRow], new: list[DatasetRow]) -> tuple[int, int, int]:
    """(added, removed, changed), worked out the slow and simple way."""
    changed = 0
    new_by_id = {r.row_id: r for r in new}
    old_ids = {r.row_id for r in old}
    old_rest, new_rest = [], [r for r in new if r.row_id not in old_ids]
    for r in old:
        other = new_by_id.get(r.row_id)
        if other is None:
            old_rest.append(r)
        elif (r.content_digest, r.split) != (other.content_digest, other.split):
            changed += 1
    ours, theirs = (
        Counter(r.content_digest for r in old_rest),
        Counter(r.content_digest for r in new_rest),
    )
    matched = (ours & theirs).total()
    # Matched pairs differ only when their split does. Copies are paired in split order.
    for digest in ours & theirs:
        a = sorted(r.split for r in old_rest if r.content_digest == digest)
        b = sorted(r.split for r in new_rest if r.content_digest == digest)
        changed += sum(x != y for x, y in zip(a, b, strict=False))
    return len(new_rest) - matched, len(old_rest) - matched, changed


@settings(
    max_examples=60,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(plan=plans)
def test_the_comparison_matches_a_simple_one(world: World, plan: Plan) -> None:
    # All examples share one database, so other versions are always around.
    service = world.service
    old_id = service.create_draft(name="Old", project_id=PROJECT).id
    service.add_rows(old_id, map(row, plan.old))
    if plan.from_parent:
        new_id = service.create_draft(project_id=PROJECT, parent_version_id=old_id).id
    else:
        new_id = service.create_draft(name="New", project_id=PROJECT).id
    service.add_rows(new_id, map(row, plan.added))
    ids = [r.row_id for r in service.iter_rows(new_id)]
    for index, text in plan.edits.items():
        if index < len(ids):
            service.edit_row(new_id, ids[index], messages=row(Item(text, Split.TRAIN)).messages)
    service.leave_out(
        new_id, [ids[i] for i in plan.left_out if i < len(ids)], LeftOutReason.BY_USER
    )
    old, new = list(service.iter_rows(old_id)), list(service.iter_rows(new_id))

    result = service.comparisons.compare(old_id, new_id)

    assert (result.added, result.removed, result.changed) == expected(old, new)
    assert result.unchanged == len(old) - result.removed - result.changed
    assert result.unchanged == len(new) - result.added - result.changed
    back = service.comparisons.compare(new_id, old_id)
    assert (back.added, back.removed, back.changed) == (
        result.removed,
        result.added,
        result.changed,
    )


@pytest.fixture
def compared(world: World) -> Comparison:
    service = world.service
    first = service.create_draft(name="Sample", project_id=PROJECT).id
    service.add_rows(first, [row(Item(i, Split.TRAIN)) for i in range(5)])
    world.freeze(first)
    second = service.create_draft(project_id=PROJECT, parent_version_id=first).id
    ids = [r.row_id for r in service.iter_rows(second)]
    service.edit_row(second, ids[1], messages=row(Item(100, Split.TRAIN)).messages)
    service.leave_out(second, [ids[2]], LeftOutReason.BY_USER)
    service.add_rows(second, [row(Item(200, Split.TRAIN))])
    return service.comparisons.compare(first, second)


def test_each_difference_opens_both_rows(world: World, compared: Comparison) -> None:
    assert (compared.added, compared.removed, compared.changed, compared.unchanged) == (1, 1, 1, 3)
    (change,) = world.service.comparisons.rows(compared.id, Change.CHANGED)
    assert change.old is not None and change.new is not None
    assert change.old.row_id == change.new.row_id
    assert change.old.messages[0].content == "Question 1?"
    assert change.new.messages[0].content == "Question 100?"
    (added,) = world.service.comparisons.rows(compared.id, Change.ADDED)
    assert added.old is None and added.new is not None
    assert added.new.messages[0].content == "Question 200?"
    (removed,) = world.service.comparisons.rows(compared.id, Change.REMOVED)
    assert removed.new is None and removed.old is not None
    assert removed.old.messages[0].content == "Question 2?"


def test_a_saved_result_is_used_again_until_the_draft_changes(
    world: World, compared: Comparison
) -> None:
    service = world.service
    old, new = compared.old_version_id, compared.new_version_id
    assert service.comparisons.compare(old, new).id == compared.id
    service.add_rows(new, [row(Item(300, Split.TRAIN))])
    assert service.comparisons.get(compared.id).out_of_date
    again = service.comparisons.compare(old, new)
    assert (again.added, again.out_of_date) == (2, False)
    with pytest.raises(ComparisonNotFoundError):
        service.comparisons.get(compared.id)


def test_the_same_file_imported_twice_has_no_differences(world: World) -> None:
    service = world.service
    ids = []
    for name in ("One", "Two"):
        ids.append(service.create_draft(name=name, project_id=PROJECT).id)
        service.add_rows(ids[-1], [row(Item(i, Split.TRAIN)) for i in range(50)])
    result = service.comparisons.compare(*ids)
    assert (result.added, result.removed, result.changed, result.unchanged) == (0, 0, 0, 50)
    assert not result.order_changed


def test_another_order_is_reported_and_is_not_a_changed_row(world: World) -> None:
    service = world.service
    ids = []
    for order in (range(3), reversed(range(3))):
        ids.append(service.create_draft(name="Sample", project_id=PROJECT).id)
        service.add_rows(ids[-1], [row(Item(i, Split.TRAIN)) for i in order])
    result = service.comparisons.compare(*ids)
    assert (result.added, result.removed, result.changed) == (0, 0, 0)
    assert result.order_changed
