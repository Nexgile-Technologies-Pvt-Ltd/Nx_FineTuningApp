"""The split by document and cluster (E11.8). The first half needs no database."""

from __future__ import annotations

from collections import Counter, defaultdict

import pytest
from hypothesis import given
from hypothesis import strategies as st
from nx_engine.contracts.datasets import DatasetsError, Split
from nx_engine.modules.datasets.split import Item, Shares, group, plan
from nx_engine.modules.datasets.split_service import SplitNotPossibleError
from nx_engine.modules.datasets.tests.conftest import World
from nx_engine.modules.datasets.tests.samples import PROJECT, chat, passage

shares = st.sampled_from([Shares(), Shares(60, 20, 20), Shares(90, 0, 10), Shares(50, 10, 40)])


@st.composite
def worlds(draw: st.DrawFn) -> tuple[list[Item], list[tuple[object, object]]]:
    """Random rows that cite random documents, and random clusters of documents."""
    documents = draw(st.integers(1, 30))
    count = draw(st.integers(0, 120))
    rows = [
        Item(
            key=key,
            ties=tuple(
                f"d{d}" for d in draw(st.lists(st.integers(1, documents), min_size=0, max_size=2))
            ),
            category=draw(st.sampled_from(["a", "b", "c", None])),
            side=draw(st.sampled_from([None, None, None, Split.TRAIN, Split.TEST])),
        )
        for key in range(count)
    ]
    clusters: list[tuple[object, object]] = [
        (f"d{d}", f"c{draw(st.integers(0, 9))}")
        for d in draw(st.sets(st.integers(1, documents), max_size=12))
    ]
    return rows, clusters


@given(worlds(), shares, st.integers(0, 10_000))
def test_no_document_or_cluster_is_on_two_sides(
    world: tuple[list[Item], list[tuple[object, object]]], wanted: Shares, seed: int
) -> None:
    rows, clusters = world
    made = plan(group(rows, clusters), wanted, seed)

    assert set(made.sides) == {r.key for r in rows}
    cluster_of = dict(clusters)
    seen: dict[object, set[Split]] = defaultdict(set)
    for row in rows:
        for tie in row.ties:
            seen[tie].add(made.sides[row.key])
            if tie in cluster_of:
                seen[cluster_of[tie]].add(made.sides[row.key])
    assert all(len(sides) == 1 for sides in seen.values())
    assert sum(made.rows.values()) == len(rows)
    assert Counter(made.sides.values()) == Counter({s: n for s, n in made.rows.items() if n})


@given(worlds(), shares, st.integers(0, 10_000))
def test_a_test_row_never_moves_to_the_training_side(
    world: tuple[list[Item], list[tuple[object, object]]], wanted: Shares, seed: int
) -> None:
    rows, clusters = world
    made = plan(group(rows, clusters), wanted, seed)
    for row in rows:
        if row.side is Split.TEST:
            assert made.sides[row.key] is Split.TEST


@given(worlds(), shares, st.integers(0, 10_000))
def test_the_same_seed_gives_the_same_split(
    world: tuple[list[Item], list[tuple[object, object]]], wanted: Shares, seed: int
) -> None:
    rows, clusters = world
    first = plan(group(rows, clusters), wanted, seed)
    assert plan(group(rows, clusters), wanted, seed).sides == first.sides


def even(documents: int, each: int) -> list[Item]:
    return [
        Item(key=d * each + r, ties=(f"d{d}",), category=f"c{d % 3}")
        for d in range(documents)
        for r in range(each)
    ]


@pytest.mark.parametrize("seed", range(10))
def test_the_shares_are_met_when_the_documents_are_small(seed: int) -> None:
    made = plan(group(even(200, 5)), Shares(), seed)
    assert made.rows == {Split.TRAIN: 800, Split.VALIDATION: 100, Split.TEST: 100}
    assert (made.without_test, made.too_large, made.too_few) == ((), None, False)


def test_another_seed_gives_another_split() -> None:
    groups = group(even(200, 5))
    assert plan(groups, Shares(), 1).sides != plan(groups, Shares(), 2).sides


@given(st.lists(st.integers(1, 40), min_size=10, max_size=60), st.integers(0, 100))
def test_the_test_side_never_grows_far_beyond_its_share(sizes: list[int], seed: int) -> None:
    items = [
        Item(key=1_000 * d + r, ties=(f"d{d}",))
        for d, size in enumerate(sizes)
        for r in range(size)
    ]
    made = plan(group(items), Shares(), seed)
    assert made.rows[Split.TEST] <= len(items) * 0.1 + max(sizes) / 2


@pytest.mark.parametrize("values", [(80, 10, 20), (110, -10, 0), (0, 50, 50)])
def test_shares_that_make_no_sense_are_refused(values: tuple[int, int, int]) -> None:
    with pytest.raises(DatasetsError):
        Shares(*values)


def test_a_small_category_gets_a_test_case() -> None:
    items = even(100, 5) + [
        Item(key=10_000 + r, ties=(f"rare{r // 2}",), category="rare") for r in range(6)
    ]
    for seed in range(20):
        made = plan(group(items), Shares(), seed)
        sides = {made.sides[i.key] for i in items if i.category == "rare"}
        assert {Split.TRAIN, Split.TEST} <= sides
        assert made.without_test == ()


# With the database


def filled(world: World, documents: int = 40, each: int = 3) -> str:
    draft = world.service.create_draft(name="Sample", project_id=PROJECT).id
    world.service.add_rows(
        draft,
        (
            chat(
                f"What does rule {d * 100 + r} of guide {d} say?",
                f"Answer {d}.{r}.",
                citations=(passage(f"{d}", f"p{r}"),),
                category="Even" if d % 2 else "Odd",
            )
            for d in range(documents)
            for r in range(each)
        ),
    )
    return draft


def sides(world: World, version_id: str) -> dict[str, set[Split]]:
    out: dict[str, set[Split]] = defaultdict(set)
    for row in world.service.iter_rows(version_id):
        for citation in row.citations:
            out[citation.document_id].add(row.split)
    return out


def test_a_draft_is_split_by_document(world: World) -> None:
    draft = filled(world)
    result = world.service.splits.split(draft, seed=7)
    assert result.rows == {Split.TRAIN: 96, Split.VALIDATION: 12, Split.TEST: 12}
    assert result.warnings == ()
    assert all(len(s) == 1 for s in sides(world, draft).values())
    assert world.service.splits.settings(draft) == (7, Shares())
    assert world.service.get_version(draft).rows_by_split == result.rows
    assert "datasets.version_split" in world.audit.actions()


def test_a_preview_changes_nothing(world: World) -> None:
    draft = filled(world)
    before = world.service.get_version(draft)
    world.service.splits.split(draft, seed=7, preview=True)
    assert world.service.get_version(draft) == before
    assert world.service.splits.settings(draft) is None


def test_documents_of_one_duplicate_cluster_stay_together(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    clusters = {f"document-{d}": f"cluster-{d // 4}" for d in range(40)}
    monkeypatch.setattr(
        world.curation,
        "get_duplicate_clusters",
        lambda ids: {i: clusters[i] for i in ids if i in clusters},
    )
    draft = filled(world)
    world.service.splits.split(draft, seed=3)
    found: dict[str, set[Split]] = defaultdict(set)
    for document, side in sides(world, draft).items():
        found[clusters[document]] |= side
    assert len(found) == 10
    assert all(len(s) == 1 for s in found.values())


def test_a_new_near_copy_of_a_test_document_goes_to_the_test_side(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    draft = filled(world)
    world.service.splits.split(draft, seed=7)
    before = sides(world, draft)
    in_test = next(d for d, s in before.items() if s == {Split.TEST})
    world.service.freeze(draft)

    monkeypatch.setattr(
        world.curation,
        "get_duplicate_clusters",
        lambda ids: {i: "cluster" for i in ids if i in (in_test, "document-copy")},
    )
    later = world.service.create_draft(project_id=PROJECT, parent_version_id=draft).id
    world.service.add_rows(
        later, [chat("Something new?", "Yes.", citations=(passage("copy", "p1"),))]
    )
    after = sides(world, later)
    assert after.pop("document-copy") == {Split.TEST}
    assert after == before


def test_one_document_with_most_of_the_rows_is_explained(world: World) -> None:
    draft = filled(world, documents=4, each=5)
    world.service.add_rows(
        draft,
        [
            chat(f"Point {i} of the large guide?", f"{i}.", citations=(passage("big", f"p{i}"),))
            for i in range(80)
        ],
    )
    with pytest.raises(SplitNotPossibleError, match=r"“Sample big.pdf” gives 80% of the") as error:
        world.service.splits.split(draft, seed=1)
    assert "Add documents from other sources" in error.value.next_step
    assert world.service.splits.settings(draft) is None


def test_a_single_document_is_explained(world: World) -> None:
    draft = filled(world, documents=1, each=5)
    with pytest.raises(SplitNotPossibleError, match="100%"):
        world.service.splits.split(draft)


def test_a_category_without_a_test_case_is_a_warning(world: World) -> None:
    draft = filled(world)
    world.service.add_rows(
        draft, [chat("Only one?", "Yes.", citations=(passage("one", "p"),), category="Lonely")]
    )
    result = world.service.splits.split(draft, seed=7)
    assert any("“Lonely”" in w for w in result.warnings)


def test_rows_without_a_document_are_split_by_question(world: World) -> None:
    draft = world.service.create_draft(name="Sample", project_id=PROJECT).id
    question = "How long does the branch have to decide on a water damage claim?"
    world.service.add_rows(
        draft,
        [
            chat(text, f"Answer {i}.")
            for i, text in enumerate(
                [question, question.upper(), question + " Please.", question]
                + [f"{word * 9} is something else?" for word in "abcdefghijklmnopqrstuvwxyz"]
            )
        ],
    )
    for seed in range(8):
        world.service.splits.split(draft, seed=seed, start_over=True)
        rows = [r for r in world.service.iter_rows(draft)][:4]
        assert len({r.split for r in rows}) == 1
        assert world.service.overlaps.check(draft).found == 0


def test_a_share_that_ends_up_far_from_the_chosen_one_is_explained(world: World) -> None:
    draft = world.service.create_draft(name="Sample", project_id=PROJECT)
    # Three categories with two documents each: every category needs one of them for the test.
    world.service.add_rows(
        draft.id,
        [
            chat(
                f"What is rule {i} of {name}?",
                citations=(passage(f"{name}{i}", "p"),),
                category=name,
            )
            for name in ("hail", "storm", "flood")
            for i in range(2)
        ],
    )
    result = world.service.splits.split(draft.id, Shares(90, 0, 10), seed=1)
    assert any("instead of 10%" in warning for warning in result.warnings)
