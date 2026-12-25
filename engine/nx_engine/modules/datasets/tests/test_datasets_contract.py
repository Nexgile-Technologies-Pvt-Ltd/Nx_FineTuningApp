"""The contract tests. They run against the fake and against the real module."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable
from dataclasses import replace

import pytest
from nx_engine.contracts.datasets import (
    CheckResult,
    Citation,
    Datasets,
    DatasetsError,
    DatasetVersion,
    ExportFormat,
    FormatNotPossibleError,
    Message,
    Mistake,
    NewRow,
    OverlapCause,
    Preference,
    RowKind,
    RowNotFoundError,
    RowNotValidError,
    RowOrigin,
    Split,
    TestCase,
    TraceUse,
    VersionFrozenError,
    VersionInUseError,
    VersionNotFoundError,
    VersionNotReadyError,
    VersionState,
)
from nx_engine.core.jobs import JobState
from nx_engine.fakes import datasets as fake
from nx_engine.fakes.catalogue import OPEN_TEACHER_ID
from nx_engine.fakes.curation import FakeCuration, sample_chunks
from nx_engine.modules.datasets.pairs import PairSettings
from nx_engine.modules.datasets.service import DatasetsService
from nx_engine.modules.datasets.support import SupportSettings
from nx_engine.modules.datasets.tests.conftest import World
from nx_engine.modules.datasets.tests.samples import cite

PROJECT = "01900000-0000-7000-8000-000000000001"
LINE = "01900000-0000-7000-8000-000000000011"


@pytest.fixture(params=["fake", "real"])
def make(request: pytest.FixtureRequest) -> Callable[[], Datasets]:
    if request.param == "fake":
        return fake.FakeDatasets
    world: World = request.getfixturevalue("world")
    world.curation = FakeCuration(replace(it, project_id=PROJECT) for it in sample_chunks())
    return lambda: world.service


def citation(name: str = "a") -> Citation:
    return Citation(
        chunk_id=f"chunk-{name}",
        chunk_digest=f"chunk-digest-{name}",
        document_id=f"document-{name}",
        document_name=f"{name}.pdf",
        document_version="1",
        document_digest=f"document-digest-{name}",
        folder="/Sample",
    )


def chat(question: str = "How long?", answer: str = "Ten days.", **changes: object) -> NewRow:
    values: dict[str, object] = {
        "kind": RowKind.CHAT,
        "messages": (
            Message(role="user", content=question),
            Message(role="assistant", content=answer),
        ),
        "origin": RowOrigin.PERSON,
        "written_by": "Sample Owner",
        "citations": (citation(),),
    }
    return NewRow(**(values | changes))  # type: ignore[arg-type]


def freeze(datasets: Datasets, version_id: str) -> DatasetVersion:
    """Rows that cite a passage need a check first. The stand-in does not ask for it."""
    if isinstance(datasets, DatasetsService) and datasets.support.status(version_id).waiting:
        datasets.runs.wait(datasets.support.start(version_id, SupportSettings()).id)
    return datasets.freeze(version_id)


def test_it_satisfies_the_contract(make: Callable[[], Datasets]) -> None:
    assert isinstance(make(), Datasets)


def test_a_draft_takes_rows_and_a_frozen_version_does_not(make: Callable[[], Datasets]) -> None:
    datasets = make()
    draft = datasets.create_draft(name="Sample", project_id=PROJECT, line_id=LINE)
    assert (draft.state, draft.number, draft.digest) == (VersionState.DRAFT, 1, None)

    assert datasets.add_rows(draft.id, [chat(), chat("Why?", "Because.")]) == 2
    frozen = freeze(datasets, draft.id)

    assert frozen.state is VersionState.FROZEN
    assert frozen.row_count == 2
    assert frozen.digest is not None and len(frozen.digest) == 64
    with pytest.raises(VersionFrozenError) as error:
        datasets.add_rows(draft.id, [chat("One more?", "No.")])
    assert error.value.next_step
    with pytest.raises(VersionFrozenError):
        freeze(datasets, draft.id)
    assert datasets.get_version(draft.id) == frozen


def test_rows_keep_their_order_and_their_trail(make: Callable[[], Datasets]) -> None:
    datasets = make()
    draft = datasets.create_draft(name="Sample", project_id=PROJECT)
    datasets.add_rows(draft.id, [chat(f"Question {i}?", f"Answer {i}.") for i in range(20)])
    rows = list(datasets.iter_rows(draft.id))
    assert [r.position for r in rows] == list(range(20))
    assert [r.messages[0].content for r in rows] == [f"Question {i}?" for i in range(20)]
    assert rows[0].citations == (citation(),)
    assert rows[0].written_by == "Sample Owner" and rows[0].written_at is not None


def test_a_new_draft_starts_with_the_rows_of_its_parent(make: Callable[[], Datasets]) -> None:
    datasets = make()
    first = datasets.create_draft(name="Sample", project_id=PROJECT)
    datasets.add_rows(first.id, [chat()])
    freeze(datasets, first.id)
    second = datasets.create_draft(project_id=PROJECT, parent_version_id=first.id)
    assert (second.number, second.dataset_id) == (2, first.dataset_id)
    assert second.dataset_name == "Sample"
    assert second.parent_version_id == first.id
    assert [r.row_id for r in datasets.iter_rows(second.id)] == [
        r.row_id for r in datasets.iter_rows(first.id)
    ]


def test_a_new_draft_can_begin_without_some_rows_of_its_parent(
    make: Callable[[], Datasets],
) -> None:
    datasets = make()
    first = datasets.create_draft(name="Sample", project_id=PROJECT)
    datasets.add_rows(first.id, [chat(question=f"Question {i}?") for i in range(4)])
    rows = list(datasets.iter_rows(first.id))
    freeze(datasets, first.id)
    second = datasets.create_draft(
        project_id=PROJECT,
        parent_version_id=first.id,
        without_rows=[rows[1].row_id, rows[2].row_id, rows[1].row_id],
    )
    assert second.row_count == 2
    left = list(datasets.iter_rows(second.id))
    assert [(r.row_id, r.position) for r in left] == [(rows[0].row_id, 0), (rows[3].row_id, 3)]
    assert datasets.get_version(first.id).row_count == 4
    datasets.add_rows(second.id, [chat(question="Another one?")])
    assert [r.position for r in datasets.iter_rows(second.id)] == [0, 3, 4]


def test_a_draft_cannot_leave_out_a_row_that_its_parent_does_not_have(
    make: Callable[[], Datasets],
) -> None:
    datasets = make()
    first = datasets.create_draft(name="Sample", project_id=PROJECT)
    datasets.add_rows(first.id, [chat()])
    [row] = datasets.iter_rows(first.id)
    before = len(datasets.list_versions(project_id=PROJECT))
    with pytest.raises(RowNotFoundError):
        datasets.create_draft(
            project_id=PROJECT, parent_version_id=first.id, without_rows=[row.row_id, "nothing"]
        )
    with pytest.raises(RowNotFoundError):
        datasets.create_draft(name="Other", project_id=PROJECT, without_rows=[row.row_id])
    assert len(datasets.list_versions(project_id=PROJECT)) == before


def test_freezing_the_same_content_points_to_the_existing_version(
    make: Callable[[], Datasets],
) -> None:
    datasets = make()
    first = datasets.create_draft(name="Sample", project_id=PROJECT)
    datasets.add_rows(first.id, [chat()])
    freeze(datasets, first.id)
    second = datasets.create_draft(name="Copy", project_id=PROJECT)
    datasets.add_rows(second.id, [chat()])
    assert freeze(datasets, second.id).id == first.id


def test_a_new_dataset_needs_a_name(make: Callable[[], Datasets]) -> None:
    with pytest.raises(DatasetsError):
        make().create_draft(project_id=PROJECT)


def test_a_row_without_an_answer_is_refused(make: Callable[[], Datasets]) -> None:
    datasets = make()
    draft = datasets.create_draft(name="Sample", project_id=PROJECT)
    with pytest.raises(RowNotValidError):
        datasets.add_rows(draft.id, [chat(answer=" ")])
    assert datasets.get_version(draft.id).row_count == 0


def test_an_empty_draft_is_not_frozen(make: Callable[[], Datasets]) -> None:
    datasets = make()
    draft = datasets.create_draft(name="Sample", project_id=PROJECT)
    with pytest.raises(VersionNotReadyError):
        freeze(datasets, draft.id)


def test_a_version_that_a_model_uses_is_not_deleted(make: Callable[[], Datasets]) -> None:
    datasets = make()
    draft = datasets.create_draft(name="Sample", project_id=PROJECT)
    datasets.add_rows(draft.id, [chat()])
    with pytest.raises(VersionNotReadyError):
        datasets.record_use(draft.id, user_kind="run", user_id="r1", user_name="Sample run")
    freeze(datasets, draft.id)
    datasets.record_use(draft.id, user_kind="model", user_id="m1", user_name="Sample model 3")
    with pytest.raises(VersionInUseError, match="Sample model 3"):
        datasets.delete_version(draft.id)
    assert datasets.get_version(draft.id).row_count == 1


def test_a_person_can_delete_a_version_although_a_model_uses_it(
    make: Callable[[], Datasets],
) -> None:
    datasets = make()
    draft = datasets.create_draft(name="Sample", project_id=PROJECT)
    datasets.add_rows(draft.id, [chat()])
    freeze(datasets, draft.id)
    datasets.record_use(draft.id, user_kind="model", user_id="m1", user_name="Sample model 3")
    datasets.delete_version(draft.id, although_in_use=True)
    with pytest.raises(VersionNotFoundError):
        datasets.get_version(draft.id)


def test_an_unused_version_can_be_deleted(make: Callable[[], Datasets]) -> None:
    datasets = make()
    draft = datasets.create_draft(name="Sample", project_id=PROJECT)
    datasets.delete_version(draft.id)
    with pytest.raises(VersionNotFoundError) as error:
        datasets.get_version(draft.id)
    assert isinstance(error.value, DatasetsError)
    assert error.value.code == "datasets.version_not_found"


def test_an_export_has_one_file_for_each_split(make: Callable[[], Datasets]) -> None:
    datasets = make()
    draft = datasets.create_draft(name="Sample", project_id=PROJECT)
    datasets.add_rows(
        draft.id, [chat(), chat("Why?", "Because.", split=Split.VALIDATION, citations=())]
    )
    version = freeze(datasets, draft.id)

    export = datasets.export(version.id, ExportFormat.CHAT)

    assert [(f.split, f.row_count) for f in export.files] == [
        (Split.TRAIN, 1),
        (Split.VALIDATION, 1),
    ]
    with datasets.open_export(export.files[0].digest) as file:
        data = file.read()
    assert len(data) == export.files[0].size
    assert [json.loads(line) for line in data.splitlines()] == [
        {
            "messages": [
                {"role": "user", "content": "How long?"},
                {"role": "assistant", "content": "Ten days."},
            ]
        }
    ]
    assert export.description["digest"] == version.digest
    only = datasets.export(version.id, ExportFormat.ROWS, splits=[Split.VALIDATION])
    assert [f.split for f in only.files] == [Split.VALIDATION]


def test_chat_rows_do_not_fit_the_preference_format(make: Callable[[], Datasets]) -> None:
    datasets = make()
    draft = datasets.create_draft(name="Sample", project_id=PROJECT)
    datasets.add_rows(draft.id, [chat()])
    with pytest.raises(FormatNotPossibleError):
        datasets.export(draft.id, ExportFormat.PREFERENCE)


def test_a_document_leads_to_every_version_it_is_in(make: Callable[[], Datasets]) -> None:
    datasets = make()
    draft = datasets.create_draft(name="Sample", project_id=PROJECT)
    datasets.add_rows(
        draft.id, [chat(), chat("Why?", "Because."), chat("Who?", "Us.", citations=())]
    )
    (use,) = datasets.document_uses("document-a")
    assert (use.version_id, use.row_count) == (draft.id, 2)
    assert datasets.document_uses("document-z") == ()


def test_a_stored_request_leads_to_every_row_that_was_made_from_it(
    make: Callable[[], Datasets],
) -> None:
    datasets = make()
    draft = datasets.create_draft(name="Sample", project_id=PROJECT)
    datasets.add_rows(
        draft.id,
        [
            chat(trace_id="trace-a"),
            chat("Why?", "Because.", trace_id="trace-b"),
            chat("Who?", "Us."),
        ],
    )
    first, second, third = datasets.iter_rows(draft.id)
    assert [row.trace_id for row in (first, second, third)] == ["trace-a", "trace-b", None]
    assert datasets.trace_uses(["trace-a", "trace-z"]) == (
        TraceUse(trace_id="trace-a", version_id=draft.id, row_id=first.row_id),
    )
    assert datasets.trace_uses([]) == ()
    # What somebody takes back: a version without the rows.
    freeze(datasets, draft.id)
    without = {use.row_id for use in datasets.trace_uses(["trace-a", "trace-b"])}
    after = datasets.create_draft(
        name="Sample", project_id=PROJECT, parent_version_id=draft.id, without_rows=without
    )
    assert [row.row_id for row in datasets.iter_rows(after.id)] == [third.row_id]
    assert {use.version_id for use in datasets.trace_uses(["trace-a", "trace-b"])} == {draft.id}


def test_the_overlap_check_finds_the_same_text_and_the_same_passage(
    make: Callable[[], Datasets],
) -> None:
    datasets = make()
    line = "01900000-0000-7000-8000-000000000012"  # A line of the sample project without data.
    draft = datasets.create_draft(name="Sample", project_id=PROJECT, line_id=line)
    datasets.add_rows(draft.id, [chat(), chat("Why?", "Because.", split=Split.TEST)])
    report = datasets.check_overlap(
        line,
        [
            TestCase(case_id="text", question="How long?"),
            TestCase(case_id="passage", question="Other?", chunk_digests=("chunk-digest-a",)),
            TestCase(case_id="none", question="Something else entirely"),
        ],
    )
    assert {(o.case_id, o.cause) for o in report.overlaps} == {
        ("text", OverlapCause.SAME_TEXT),
        ("passage", OverlapCause.SAME_PASSAGE),
    }
    assert (report.cases_checked, report.rows_checked) == (3, 1)


def test_the_audience_names_its_version(make: Callable[[], Datasets]) -> None:
    datasets = make()
    draft = datasets.create_draft(name="Sample", project_id=PROJECT)
    datasets.add_rows(draft.id, [chat()])
    audience = datasets.audience(draft.id)
    assert audience.version_id == draft.id
    # Nobody recorded permissions for this document, so it counts as restricted.
    assert (audience.known, audience.everyone) == (False, False)
    # Until somebody says who can call the models, only the people of the project count.
    check = datasets.check_audience(draft.id, LINE)
    assert (check.allowed, check.is_stated) == (True, False)
    with pytest.raises(VersionNotFoundError):
        datasets.check_audience("01900000-0000-7000-8000-999999999999", LINE)


def test_the_fake_says_that_its_data_is_made_up() -> None:
    datasets = fake.FakeDatasets()
    assert fake.IS_FAKE and datasets.is_fake
    chat_version = datasets.get_version(fake.CHAT_VERSION_ID)
    preferences = datasets.get_version(fake.PREFERENCE_VERSION_ID)
    draft = datasets.get_version(fake.DRAFT_VERSION_ID)
    assert all(v.sample_data for v in (chat_version, preferences, draft))
    assert (chat_version.row_count, chat_version.state) == (120, VersionState.FROZEN)
    assert (preferences.row_count, preferences.kinds) == (24, (RowKind.PREFERENCE,))
    assert (draft.row_count, draft.state) == (5, VersionState.DRAFT)
    assert datasets.export(preferences.id, ExportFormat.PREFERENCE).files


def test_the_sample_split_keeps_each_document_on_one_side() -> None:
    datasets = fake.FakeDatasets()
    sides: dict[str, set[Split]] = {}
    for row in datasets.iter_rows(fake.CHAT_VERSION_ID):
        sides.setdefault(row.citations[0].document_id, set()).add(row.split)
    assert all(len(side) == 1 for side in sides.values())


def test_the_records_cannot_be_changed() -> None:
    version = fake.FakeDatasets().get_version(fake.CHAT_VERSION_ID)
    with pytest.raises(dataclasses.FrozenInstanceError):
        version.row_count = 1  # type: ignore[misc]


def test_the_rows_of_one_document_come_in_pages(make: Callable[[], Datasets]) -> None:
    datasets = make()
    version = datasets.create_draft(name="Sample", project_id=PROJECT).id
    names = ["a", "b", "a", "c", "a"]
    datasets.add_rows(
        version,
        [chat(f"Question {i}?", citations=(citation(name),)) for i, name in enumerate(names)],
    )
    every = list(datasets.iter_rows(version))
    of_a = [every[0], every[2], every[4]]
    assert list(datasets.iter_rows(version, document_id="document-a")) == of_a
    assert list(datasets.iter_rows(version, chunk_id="chunk-a")) == of_a
    later = datasets.iter_rows(version, document_id="document-a", after=of_a[0].position)
    assert list(later) == of_a[1:]
    assert list(datasets.iter_rows(version, after=every[3].position)) == every[4:]
    assert list(datasets.iter_rows(version, document_id="document-a", chunk_id="chunk-b")) == []


def test_new_rows_are_compared_with_the_test_data_before_they_are_added(
    make: Callable[[], Datasets],
) -> None:
    datasets = make()
    case = TestCase(case_id="1", question="How long?", chunk_digests=("chunk-digest-b",))
    datasets.check_overlap(LINE, [case], test_set_id="set")
    rows = [
        # A prompt that has no answer yet.
        chat("How long?", messages=(Message(role="user", content="How long?"),), citations=()),
        chat("Something else?"),
        chat("Another passage?", citations=(citation("a"), citation("b"))),
    ]
    assert datasets.find_test_overlaps(LINE, rows) == {
        0: OverlapCause.SAME_TEXT,
        2: OverlapCause.SAME_PASSAGE,
    }
    assert datasets.find_test_overlaps(LINE, []) == {}
    assert datasets.find_test_overlaps("01900000-0000-7000-8000-000000000012", rows) == {}
    datasets.forget_test_set("set")
    assert datasets.find_test_overlaps(LINE, rows) == {}


def test_another_module_can_start_the_check_of_answers(make: Callable[[], Datasets]) -> None:
    datasets = make()
    draft = datasets.create_draft(name="Sample", project_id=PROJECT, line_id=LINE)
    datasets.add_rows(draft.id, [chat("Typed by hand?", citations=())])
    with pytest.raises(DatasetsError):
        datasets.start_support_check(draft.id)
    cited = (cite(sample_chunks()[0]),)
    rows = [chat("What?", "A rule.", citations=cited), chat("How much?", "9,412.", citations=cited)]
    datasets.add_rows(draft.id, rows)
    before = datasets.support_result(draft.id)
    assert (before.waiting, before.without_passage, before.left_out) == (2, 1, 0)
    if isinstance(datasets, fake.FakeDatasets):
        datasets.unsupported.add("9,412")

    run_id = datasets.start_support_check(draft.id)
    if isinstance(datasets, DatasetsService):
        datasets.runs.wait(run_id)
    after = datasets.support_result(draft.id)
    assert (after.waiting, after.without_passage, after.left_out) == (0, 1, 1)
    assert not after.is_running
    assert sum(after.results.values()) == 1
    assert CheckResult.NOT_CHECKED not in after.results
    assert datasets.get_version(draft.id).row_count == 2


def test_another_module_can_let_the_last_teacher_write_more_pairs(
    make: Callable[[], Datasets],
) -> None:
    datasets = make()
    old = datasets.create_draft(name="Sample", project_id=PROJECT, line_id=LINE)
    new = datasets.create_draft(name="Refreshed", project_id=PROJECT, line_id=LINE)
    chunk_ids = [chunk.id for chunk in sample_chunks()[:2]]
    with pytest.raises(DatasetsError):  # Nobody has chosen a teacher yet.
        datasets.start_pairs(new.id, chunk_ids=chunk_ids, like_version_id=old.id)
    if isinstance(datasets, DatasetsService):
        settings = PairSettings(model_id=OPEN_TEACHER_ID, per_passage=1)
        datasets.runs.wait(datasets.pairs.start(old.id, settings).id)
    else:
        datasets.add_rows(old.id, [chat(teacher=fake.SAMPLE_TEACHER)])
    with pytest.raises(DatasetsError):
        datasets.start_pairs(new.id, chunk_ids=["unknown"], like_version_id=old.id)

    run_id = datasets.start_pairs(new.id, chunk_ids=chunk_ids, like_version_id=old.id)
    if isinstance(datasets, DatasetsService):
        datasets.runs.wait(run_id)
    work = datasets.work(run_id)
    assert (work.state, work.done, work.total) == (JobState.SUCCEEDED, 2, 2)
    assert (work.problem, work.next_step) == (None, None)
    assert {c.chunk_id for r in datasets.iter_rows(new.id) for c in r.citations} == set(chunk_ids)
    with pytest.raises(DatasetsError):
        datasets.work("unknown")


def pair(name: str, better: str, worse: str) -> NewRow:
    return NewRow(
        kind=RowKind.PREFERENCE,
        messages=(Message(role="user", content=f"{name}?"),),
        chosen=(Message(role="assistant", content=better),),
        rejected=(Message(role="assistant", content=worse),),
        origin=RowOrigin.PERSON,
        preference=Preference(reason="Sample reason.", mistake=Mistake.WRONG_FACT),
    )


def test_the_report_on_pairs_counts_and_warns(make: Callable[[], Datasets]) -> None:
    datasets = make()
    draft = datasets.create_draft(name="Sample", project_id=PROJECT, line_id=LINE)
    assert datasets.preference_report(draft.id).pairs == 0
    datasets.add_rows(draft.id, [pair("a", "It takes ten days.", "It takes two."), chat("b?")])
    report = datasets.preference_report(draft.id)
    assert (report.version_id, report.pairs, report.to_train, report.alike) == (draft.id, 1, 1, 0)
    assert (report.chosen_length, report.rejected_length) == (15, 11)
    assert report.longer == pytest.approx(4 / 11)
    assert report.mistakes == {Mistake.WRONG_FACT: 1}
    assert report.chosen_by == {RowOrigin.PERSON: 1}
    assert any("longer" in warning for warning in report.warnings)
    assert report.problem is not None
    assert report.next_step
    (row, _) = datasets.iter_rows(draft.id)
    assert row.preference == Preference(reason="Sample reason.", mistake=Mistake.WRONG_FACT)
    with pytest.raises(VersionNotFoundError):
        datasets.preference_report("01900000-0000-7000-8000-00000000dead")
