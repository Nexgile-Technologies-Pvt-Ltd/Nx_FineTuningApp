"""Traces, against data whose links are known, and one direction against the other."""

from __future__ import annotations

import itertools
import sqlite3
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from nx_engine.contracts.datasets import (
    Citation,
    Message,
    NewRow,
    RowKind,
    RowOrigin,
    TeacherRecord,
)
from nx_engine.contracts.registry import (
    DatasetRef,
    Direction,
    InvalidCursorError,
    NodeKind,
    Score,
    ScoreAgainst,
    TeacherRef,
    Trace,
    TraceNode,
    TraceNotFoundError,
    Version,
    VersionOrigin,
)
from nx_engine.contracts.sources import DocumentState
from nx_engine.core.registry import ModuleNotAvailableError
from nx_engine.fakes.datasets import CHAT_VERSION_ID, DRAFT_VERSION_ID, SAMPLE_PROJECT_ID
from nx_engine.fakes.registry import SAMPLE_START, sample_digest, sample_new_version

from .contract_suite import Harness, TraceSuite
from .support import World

BACK, FORWARD = Direction.BACKWARD, Direction.FORWARD
K = NodeKind


class TestTraceOfTheService(TraceSuite):
    @pytest.fixture
    def harness(self, world: World) -> Harness:
        return world.harness()


def test_the_first_page_holds_every_kind_of_the_shared_suite(world: World) -> None:
    trace = world.service.trace(world.add().id, BACK, limit=200)
    assert {n.kind for n in trace.nodes} >= {K.RUN, K.BASE_MODEL, K.DATASET_VERSION, K.TEACHER}


# Data with known links


def passage(document: str, page: int, folder: str = "/Claims") -> Citation:
    return Citation(
        chunk_id=f"{document}-p{page}",
        chunk_digest=sample_digest(f"{document} {page}"),
        document_id=document,
        document_name=f"{document}.pdf",
        document_version="1",
        document_digest=sample_digest(document),
        folder=folder,
        page=page,
    )


def dataset(
    world: World,
    name: str,
    rows: Sequence[Sequence[Citation]],
    teacher: str | None = None,
    *,
    freeze: bool = True,
) -> DatasetRef:
    draft = world.datasets.create_draft(project_id=SAMPLE_PROJECT_ID, name=name)
    world.datasets.add_rows(
        draft.id,
        [
            NewRow(
                kind=RowKind.CHAT,
                messages=(
                    Message(role="user", content=f"{name}, question {number}"),
                    Message(role="assistant", content="Made-up answer"),
                ),
                origin=RowOrigin.TEACHER,
                citations=tuple(citations),
                teacher=None
                if teacher is None
                else TeacherRecord(
                    model_id=teacher, provider="Made up", terms_version="1", prompt_version=None
                ),
            )
            for number, citations in enumerate(rows)
        ],
    )
    if not freeze:
        return DatasetRef(dataset_version_id=draft.id, digest="")
    frozen = world.datasets.freeze(draft.id)
    assert frozen.digest is not None
    return DatasetRef(dataset_version_id=frozen.id, digest=frozen.digest)


def version(
    world: World, run_id: str, *datasets: DatasetRef, parent: Version | None = None
) -> Version:
    new = sample_new_version(run_id)
    return world.register(
        replace(new, datasets=datasets, parent_version_id=None if parent is None else parent.id)
    )


def ids(trace: Trace, *kinds: NodeKind) -> set[str]:
    return {node.id for node in trace.nodes if node.kind in kinds}


def every_node(
    world: World, id: str, direction: Direction, kind: NodeKind, limit: int = 200
) -> Iterator[TraceNode]:
    cursor = None
    while True:
        page = world.service.trace(id, direction, kind=kind, cursor=cursor, limit=limit)
        yield from page.nodes
        cursor = page.next_cursor
        if cursor is None:
            return


def test_from_a_version_to_a_single_passage(world: World) -> None:
    data = dataset(world, "Claims", [[passage("policy", 3)], [passage("guide", 7)]])
    trace = world.service.trace(version(world, "run-1", data).id, BACK)
    assert ids(trace, K.CHUNK) == {"policy-p3", "guide-p7"}
    assert ids(trace, K.DOCUMENT) == {"policy", "guide"}
    assert ids(trace, K.FOLDER) == {f"{SAMPLE_PROJECT_ID}:/Claims"}
    chunk = next(node for node in trace.nodes if node.id == "policy-p3")
    assert chunk.label == "policy.pdf, page 3"
    assert chunk.digest == sample_digest("policy 3")
    rows = {node.label for node in trace.nodes if node.kind is K.ROW}
    assert rows == {"Row 1 of Claims, version 1", "Row 2 of Claims, version 1"}


def test_from_a_document_to_every_dataset_and_version(world: World) -> None:
    policy, guide = passage("policy", 1), passage("guide", 1)
    both = dataset(world, "Both", [[policy], [guide], [policy, passage("policy", 2)]])
    only_guide = dataset(world, "Only guide", [[guide]])
    unused = dataset(world, "Not trained on", [[policy]])
    first = version(world, "run-1", both)
    version(world, "run-2", only_guide)
    third = version(world, "run-3", only_guide, both)
    trace = world.service.trace("policy", FORWARD)
    assert ids(trace, K.DATASET_VERSION) == {both.dataset_version_id, unused.dataset_version_id}
    assert ids(trace, K.VERSION) == {first.id, third.id}
    assert ids(trace, K.CHUNK) == {"policy-p1", "policy-p2"}
    # One row that cites two passages of the document is still one row.
    rows = {e.target_id: e.rows for e in trace.edges if e.source_id == "policy"}
    assert rows == {both.dataset_version_id: 2, unused.dataset_version_id: 1}
    assert next(g.count for g in trace.groups if g.kind is K.ROW) == 3


def test_a_draft_with_the_document_is_named_too(world: World) -> None:
    document = world.sources.list_documents().items[0]
    cited = replace(passage("x", 1), document_id=document.id)
    draft = dataset(world, "Draft", [[cited]], freeze=False)
    trace = world.service.trace(document.id, FORWARD)
    assert ids(trace, K.DATASET_VERSION) == {draft.dataset_version_id}
    assert trace.is_complete
    assert "is a draft" in trace.gaps[0].reason


def test_a_document_that_touched_nothing_has_an_empty_trace(world: World) -> None:
    document = world.sources.list_documents().items[0]
    trace = world.service.trace(document.id, FORWARD)
    assert (trace.root.label, trace.nodes, trace.gaps) == (document.name, (), ())


def test_the_trace_works_after_the_source_was_deleted(world: World) -> None:
    document = world.sources.list_documents().items[0]
    cited = replace(passage("x", 1), document_id=document.id, document_name=document.name)
    made = version(world, "run-1", dataset(world, "Claims", [[cited]]))
    [before] = [n for n in world.service.trace(made.id, BACK).nodes if n.kind is K.DOCUMENT]
    assert not before.deleted
    world.sources.set_state(document.id, DocumentState.DELETED)
    [after] = [n for n in world.service.trace(made.id, BACK).nodes if n.kind is K.DOCUMENT]
    assert (after.deleted, after.label) == (True, document.name)
    forward = world.service.trace(document.id, FORWARD)
    assert forward.root.deleted
    assert ids(forward, K.VERSION) == {made.id}


def test_a_dataset_without_sources_ends_the_trace_and_says_so(world: World) -> None:
    made = version(world, "run-1", dataset(world, "Imported", [[], []]))
    trace = world.service.trace(made.id, BACK)
    assert ids(trace, K.DOCUMENT, K.CHUNK) == set()
    [gap] = trace.gaps
    assert "names no source document for any of its 2 rows" in gap.reason
    assert trace.is_complete


def test_some_rows_without_a_source_are_counted(world: World) -> None:
    made = version(world, "run-1", dataset(world, "Mixed", [[], [passage("policy", 1)]]))
    [gap] = world.service.trace(made.id, BACK).gaps
    assert gap.reason == "1 of 2 rows of Mixed, version 1 name no source document."


def test_an_import_that_names_no_data_says_so(world: World) -> None:
    new = replace(
        sample_new_version("import-1"), origin=VersionOrigin.IMPORT, datasets=(), note="From Kim"
    )
    trace = world.service.trace(world.register(new).id, BACK)
    assert "without a word about its data" in trace.gaps[0].reason
    assert trace.is_complete


def test_the_chain_goes_on_through_a_fork(world: World) -> None:
    first = version(world, "run-1", dataset(world, "Old", [[passage("policy", 1)]]))
    second = version(world, "run-2", dataset(world, "New", [[passage("guide", 1)]]), parent=first)
    third = version(world, "run-3", dataset(world, "Newest", [[]]), parent=second)
    back = world.service.trace(third.id, BACK)
    assert ids(back, K.VERSION) == {first.id, second.id}
    assert ids(back, K.DOCUMENT) == {"policy", "guide"}
    assert ids(world.service.trace("policy", FORWARD), K.VERSION) == {first.id, second.id, third.id}
    assert ids(world.service.trace("guide", FORWARD), K.VERSION) == {second.id, third.id}


def test_tests_are_part_of_the_trace(world: World) -> None:
    made = version(world, "run-1", dataset(world, "Claims", [[]]))
    score = Score(
        evaluation_id="evaluation-1",
        test_set_version_id="test-set-1",
        against=ScoreAgainst.SOURCE_TRUTH,
        value=0.9,
        low=0.8,
        high=0.95,
        cases=200,
        measured_at=SAMPLE_START,
    )
    world.service.add_scores(made.id, [score])
    back = world.service.trace(made.id, BACK)
    assert ids(back, K.EVALUATION, K.TEST_SET_VERSION) == {"evaluation-1", "test-set-1"}
    assert ids(world.service.trace("test-set-1", FORWARD), K.VERSION) == {made.id}
    assert ids(world.service.trace("evaluation-1", BACK), K.TEST_SET_VERSION) == {"test-set-1"}


def test_the_approvers_are_part_of_the_trace(world: World) -> None:
    data = dataset(world, "Claims", [[passage("policy", 1)]])
    made = version(world, "run-1", data)
    trace = world.service.trace(made.id, Direction.BACKWARD)
    [node] = [node for node in trace.nodes if node.kind is K.DECISION]
    assert node.label.startswith("Release Sample: Claims triage, v1: approved by Local user on ")
    assert any((edge.source_id, edge.target_id) == (node.id, made.id) for edge in trace.edges)
    ahead = world.service.trace(node.id, Direction.FORWARD)
    assert [n.id for n in ahead.nodes if n.kind is K.VERSION] == [made.id]


def test_a_teacher_leads_to_its_datasets_and_versions(world: World) -> None:
    data = dataset(world, "Written by a teacher", [[passage("policy", 1)]], teacher="teacher-x")
    made = version(world, "run-1", data)
    trace = world.service.trace("teacher-x", FORWARD)
    assert ids(trace, K.DATASET_VERSION, K.VERSION) == {data.dataset_version_id, made.id}


def test_one_dataset_is_part_of_the_trace_without_its_versions(world: World) -> None:
    data = dataset(world, "Claims", [[passage("policy", 1)]])
    version(world, "run-1", data)
    trace = world.service.trace(data.dataset_version_id, BACK)
    assert {n.kind for n in trace.nodes} == {K.ROW, K.CHUNK, K.DOCUMENT, K.FOLDER}


def test_a_run_is_made_of_the_same_as_its_version(world: World) -> None:
    made = version(world, "run-1", dataset(world, "Claims", [[passage("policy", 1)]]))
    of_version = {(n.kind, n.id) for n in world.service.trace(made.id, BACK).nodes}
    of_run = {(n.kind, n.id) for n in world.service.trace("run-1", BACK).nodes}
    # The decision was about the version, and not about its run.
    assert of_run == {one for one in of_version if one[0] not in (K.RUN, K.DECISION)}


# Pages


def test_a_large_trace_shows_groups_first_and_pages_through(world: World) -> None:
    rows = [[passage(f"doc-{n % 40:02}", n)] for n in range(1000)]
    made = version(world, "run-1", dataset(world, "Large", rows))
    first = world.service.trace(made.id, BACK, limit=10)
    counts = {group.kind: group.count for group in first.groups}
    assert (counts[K.ROW], counts[K.CHUNK], counts[K.DOCUMENT]) == (1000, 1000, 40)
    assert len(first.nodes) == 10
    nodes = [(n.kind, n.id) for n in every_node(world, made.id, BACK, K.VERSION, limit=97)]
    assert len(nodes) == len(set(nodes)) == sum(counts.values())
    documents = world.service.trace(made.id, BACK, only=[K.DOCUMENT], limit=30)
    assert [n.kind for n in documents.nodes] == [K.DOCUMENT] * 30
    assert documents.next_cursor is not None
    rest = world.service.trace(
        made.id, BACK, only=[K.DOCUMENT], cursor=documents.next_cursor, limit=30
    )
    assert (len(rest.nodes), rest.next_cursor) == (10, None)


def test_a_place_that_is_not_valid_is_refused(world: World) -> None:
    made = world.add()
    with pytest.raises(InvalidCursorError):
        world.service.trace(made.id, BACK, cursor="-1")
    with pytest.raises(ValueError, match="limit"):
        world.service.trace(made.id, BACK, limit=0)
    with pytest.raises(TraceNotFoundError):
        world.service.trace(made.id, BACK, kind=K.DOCUMENT)


# The daily check


def test_the_check_finds_nothing_when_all_is_well(world: World) -> None:
    data = dataset(world, "Claims", [[passage("policy", 1)], [passage("guide", 1)]])
    version(world, "run-1", data)
    report = world.service.check_links()
    assert report.errors == ()
    assert report.versions == 1
    assert world.service.lineage.last_check() == report


def test_the_check_needs_the_datasets_only_when_there_is_a_version(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def not_there() -> None:
        raise ModuleNotAvailableError("Datasets")

    monkeypatch.setattr(world.datasets, "list_versions", not_there)
    assert world.service.check_links().gaps == ()
    version(world, "run-1", dataset(world, "Claims", [[passage("policy", 1)]]))
    [gap] = world.service.check_links().errors
    assert "“Datasets” is not available" in gap.reason


def test_the_check_reports_a_dataset_that_is_gone(world: World) -> None:
    data = dataset(world, "Claims", [[passage("policy", 1)]])
    version(world, "run-1", data)
    del world.datasets.versions[data.dataset_version_id]
    assert "A dataset behind Sample: Claims triage, v1 cannot be found." in [
        gap.reason for gap in world.service.check_links().errors
    ]


def test_the_check_reports_a_dataset_with_other_content(world: World) -> None:
    data = dataset(world, "Claims", [[passage("policy", 1)]])
    version(world, "run-1", replace(data, digest=sample_digest("something else")))
    [gap] = world.service.check_links().errors
    assert "is not the content that Sample: Claims triage, v1 was trained on" in gap.reason


def test_the_check_reports_when_both_directions_disagree(world: World) -> None:
    data = dataset(world, "Claims", [[passage("policy", 1)], [passage("policy", 2)]])
    made = version(world, "run-1", data)
    world.service.trace(made.id, BACK)
    world.datasets.rows[data.dataset_version_id].pop()
    [gap] = world.service.check_links().errors
    assert gap.reason == "2 rows were made from “policy.pdf”, but the dataset now names 1."


def test_a_trace_names_a_dataset_that_cannot_be_read(world: World) -> None:
    data = dataset(world, "Claims", [[passage("policy", 1)]])
    made = version(world, "run-1", data)
    del world.datasets.versions[data.dataset_version_id]
    trace = world.service.trace(made.id, BACK)
    assert not trace.is_complete
    [gap] = trace.gaps
    assert (gap.kind, gap.id, gap.is_error) == (K.DATASET_VERSION, data.dataset_version_id, True)
    [node] = [n for n in trace.nodes if n.kind is K.DATASET_VERSION]
    assert node.label == "Claims, version 1", "its links were kept with the release"


def test_a_trace_names_a_dataset_that_was_never_read(world: World) -> None:
    data = dataset(world, "Claims", [[passage("policy", 1)]])
    made = world.service.register(replace(sample_new_version("run-1"), datasets=(data,)))
    del world.datasets.versions[data.dataset_version_id]
    trace = world.service.trace(made.id, BACK)
    assert not trace.is_complete
    [node] = [n for n in trace.nodes if n.kind is K.DATASET_VERSION]
    assert node.deleted


def test_the_links_are_in_a_restored_copy_of_the_database(world: World, tmp_path: Path) -> None:
    data = dataset(world, "Claims", [[passage("policy", 1)]])
    made = version(world, "run-1", data)
    before = world.service.trace(made.id, BACK)
    copy = tmp_path / "restored.db"
    with closing(sqlite3.connect(world.database.path)) as connection:
        connection.execute("VACUUM INTO ?", (str(copy),))
    restored = World(copy, datasets=world.datasets)
    try:
        assert restored.service.trace(made.id, BACK) == before
        assert restored.service.check_links().errors == ()
    finally:
        restored.database.close()


# Both directions agree, whatever the links are


@dataclass
class Plan:
    datasets: list[list[list[int]]]
    """For each dataset its rows, and for each row the numbers of its passages."""
    teachers: list[int]
    versions: list[tuple[list[int], int | None]]
    """For each version its datasets, and the version it was made from."""


@st.composite
def plans(draw: st.DrawFn) -> Plan:
    rows = st.lists(st.lists(st.integers(0, 11), max_size=3), min_size=1, max_size=4)
    datasets = draw(st.lists(rows, min_size=1, max_size=4))
    numbers = st.lists(st.integers(0, len(datasets) - 1), min_size=1, max_size=3, unique=True)
    versions = []
    for n in range(draw(st.integers(1, 5))):
        parent = draw(st.none() | st.integers(0, n - 1)) if n else None
        versions.append((draw(numbers), parent))
    teachers = draw(st.lists(st.integers(0, 2), min_size=len(datasets), max_size=len(datasets)))
    return Plan(datasets, teachers, versions)


def numbered_passage(number: int) -> Citation:
    """Twelve passages in six documents in three folders."""
    return passage(f"doc-{number // 2}", number, folder=f"/Folder {number // 4}")


@pytest.fixture(scope="module")
def folders() -> Iterator[Iterator[Path]]:
    with tempfile.TemporaryDirectory() as name:
        yield (Path(name) / f"{n}.db" for n in itertools.count())


@settings(max_examples=25, deadline=None)
@given(plan=plans())
def test_backward_and_forward_agree(folders: Iterator[Path], plan: Plan) -> None:
    world = World(next(folders))
    try:
        made_datasets = [
            dataset(
                world,
                f"Data {n}",
                [[numbered_passage(p) for p in row] for row in rows],
                teacher=f"teacher-{plan.teachers[n]}",
            )
            for n, rows in enumerate(plan.datasets)
        ]
        made: list[Version] = []
        for n, (numbers, parent) in enumerate(plan.versions):
            new = replace(
                sample_new_version(f"run-{n}"),
                datasets=[made_datasets[d] for d in numbers],
                teachers=[TeacherRef(model_id=f"run-teacher-{n % 2}", name="Made up")],
                parent_version_id=None if parent is None else made[parent].id,
            )
            made.append(world.register(new))

        behind: dict[str, set[tuple[NodeKind, str]]] = {}
        for v in made:
            behind[v.id] = {
                (n.kind, n.id)
                for n in every_node(world, v.id, BACK, K.VERSION)
                if n.kind is not K.ROW
            }
        # Against the plan, so that both directions cannot be wrong in the same way.
        for n, v in enumerate(made):
            wanted: set[str] = set()
            step: int | None = n
            while step is not None:
                numbers, step = plan.versions[step]
                wanted |= {
                    numbered_passage(p).chunk_id
                    for d in numbers
                    for row in plan.datasets[d]
                    for p in row
                }
            assert {id for kind, id in behind[v.id] if kind is K.CHUNK} == wanted

        for kind, id in set().union(*behind.values()):
            ahead = {n.id for n in every_node(world, id, FORWARD, kind) if n.kind is K.VERSION}
            assert ahead == {v.id for v in made if (kind, id) in behind[v.id]}, (kind, id)
        assert world.service.check_links().errors == ()
    finally:
        world.database.close()


def test_the_samples_of_the_datasets_module_can_be_traced(world: World) -> None:
    made = world.add()
    trace = world.service.trace(made.id, BACK, only=[K.DOCUMENT])
    assert len(trace.nodes) == 12
    forward = world.service.trace(trace.nodes[0].id, FORWARD)
    assert {CHAT_VERSION_ID, DRAFT_VERSION_ID} <= ids(forward, K.DATASET_VERSION)
