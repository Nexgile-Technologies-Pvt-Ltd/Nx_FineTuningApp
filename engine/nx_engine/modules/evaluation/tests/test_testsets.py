"""E16.1: versions, slices and the blind part of a test set."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine

from nx_engine.contracts.evaluation import (
    BlindLimitReachedError,
    BlindState,
    EvaluationError,
    TestSet,
    TestSetNotFoundError,
)
from nx_engine.contracts.security import AuditResult, AuditUnavailableError
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.security import FakeAudit
from nx_engine.modules.evaluation.cases import (
    NOT_ASSIGNED,
    BlindUseKind,
    CaseOrigin,
    CaseText,
    Importance,
    NewCase,
)
from nx_engine.modules.evaluation.importing import hold_out
from nx_engine.modules.evaluation.models import Base
from nx_engine.modules.evaluation.sealing import AesSealer, SealBrokenError
from nx_engine.modules.evaluation.tests.helpers import (
    KEY,
    LINE,
    MARKER,
    blind_case,
    make_test_sets,
    memory_db,
    open_case,
    session_factory,
)
from nx_engine.modules.evaluation.testsets import (
    CaseChange,
    CaseFilter,
    CaseHiddenError,
    CasesNotValidError,
    ReasonNeededError,
    TestSetChangedError,
    TestSets,
    workspace_sealer,
)


@pytest.fixture
def made() -> tuple[TestSets, FakeAudit, TestSet]:
    sets, audit = make_test_sets()
    cases = [open_case(n, critical=n == 0) for n in range(6)] + [blind_case(n) for n in range(4)]
    return sets, audit, sets.create(line_id=LINE, name="Sample cases", cases=cases)


def everything_shown(sets: TestSets, test_set: TestSet) -> str:
    """All that the module hands out about a test set, as one text."""
    shown: list[object] = [
        sets.get(test_set.id),
        sets.for_line(LINE),
        sets.info(test_set.id),
        sets.versions(test_set.id),
        sets.cases(test_set.id, limit=200),
        sets.cases(test_set.id, where=CaseFilter(text=MARKER)),
        sets.cases(test_set.id, where=CaseFilter(text="hidden")),
        sets.blind_uses(test_set.id),
        *sets.export(test_set.id),
    ]
    return "\n".join(map(repr, shown))


# --- The blind part appears nowhere ---------------------------------------


def test_blind_text_is_in_no_list_search_export_or_log(
    made: tuple[TestSets, FakeAudit, TestSet], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    sets, audit, test_set = made
    assert MARKER not in everything_shown(sets, test_set)
    assert MARKER not in repr(audit.entries)
    assert MARKER not in caplog.text
    page = sets.cases(test_set.id, limit=200)
    assert len(page.items) == 6
    assert page.hidden_blind_cases == 4


def test_a_search_does_not_say_how_many_blind_cases_match(
    made: tuple[TestSets, FakeAudit, TestSet],
) -> None:
    sets, _, test_set = made
    found = sets.cases(test_set.id, where=CaseFilter(text=MARKER))
    nothing = sets.cases(test_set.id, where=CaseFilter(text="no such words"))
    assert not found.items
    assert found.hidden_blind_cases == nothing.hidden_blind_cases == 4


def test_errors_never_repeat_blind_text(made: tuple[TestSets, FakeAudit, TestSet]) -> None:
    sets, _, test_set = made
    hidden = next(c for c in sets.cases_for_run(test_set.id, 1, include_blind=True) if c.blind)
    with pytest.raises(CaseHiddenError) as refused:
        sets.case(hidden.id)
    copied = NewCase(text=hidden.text)
    with pytest.raises(CasesNotValidError) as twice:
        sets.change(test_set.id, base_version=1, reason="Add", add=[copied])
    for error in (refused.value, twice.value):
        assert MARKER not in f"{error!r} {error.detail} {error.next_step}"
    assert "1 blind case asks the same question" in twice.value.detail


def test_blind_text_is_not_readable_in_the_file(tmp_path: Path) -> None:
    path = tmp_path / "workspace.db"
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    sets, _ = make_test_sets(session_factory(engine))
    sets.create(line_id=LINE, name="Sample", cases=[open_case(1), blind_case(2)])
    engine.dispose()
    content = path.read_bytes()
    assert b"Sample question 1" in content
    assert MARKER.encode() not in content
    assert b"hidden question" not in content


def test_sealed_text_needs_the_same_key_and_the_same_case() -> None:
    sealer = AesSealer(KEY)
    sealed = sealer.seal("Sample text", about="case-1")
    assert sealer.open(sealed, about="case-1") == "Sample text"
    for other, about in ((sealer, "case-2"), (AesSealer(b"x" * 32), "case-1")):
        with pytest.raises(SealBrokenError):
            other.open(sealed, about=about)
    with pytest.raises(SealBrokenError):
        sealer.open(sealed[:-1] + bytes([sealed[-1] ^ 1]), about="case-1")


def test_the_key_stays_with_the_workspace() -> None:
    session = memory_db()
    sealed = workspace_sealer(session).seal("Sample text", about="case-1")
    assert workspace_sealer(session).open(sealed, about="case-1") == "Sample text"
    with pytest.raises(SealBrokenError):
        workspace_sealer(memory_db()).open(sealed, about="case-1")


# --- Looks are counted and limited ----------------------------------------


def test_each_blind_run_is_logged_and_the_limit_is_enforced(
    made: tuple[TestSets, FakeAudit, TestSet],
) -> None:
    sets, audit, test_set = made
    for n in range(10):
        sets.use_blind(test_set.id, 1, run_id=f"run-{n}", reason="Sample run")
    assert sets.get(test_set.id).blind_runs_used == 10
    with pytest.raises(BlindLimitReachedError) as refused:
        sets.use_blind(test_set.id, 1, run_id="run-10", reason="Sample run")
    assert "10 are allowed" in refused.value.detail
    assert "new blind cases" in refused.value.next_step
    uses = sets.blind_uses(test_set.id)
    assert [u.kind for u in uses] == [BlindUseKind.REFUSED] + [BlindUseKind.RUN] * 10
    logged = [e.result for e in audit.entries if e.action == "evaluation.blind_set_used"]
    assert logged == [AuditResult.SUCCEEDED] * 10 + [AuditResult.REFUSED]
    assert sets.get(test_set.id).blind_runs_used == 10


def test_a_run_without_a_result_gives_its_look_back(
    made: tuple[TestSets, FakeAudit, TestSet],
) -> None:
    sets, _, test_set = made
    sets.use_blind(test_set.id, 1, run_id="run-1", reason="Sample run")
    sets.release_blind_use("run-1")
    assert sets.get(test_set.id).blind_runs_used == 0
    assert [u.counted for u in sets.blind_uses(test_set.id)] == [False]


def test_a_small_change_does_not_give_new_looks_at_old_cases(
    made: tuple[TestSets, FakeAudit, TestSet],
) -> None:
    sets, _, test_set = made
    for n in range(10):
        sets.use_blind(test_set.id, 1, run_id=f"run-{n}", reason="Sample run")
    second = sets.change(
        test_set.id, base_version=1, reason="One more", add=[open_case(50), blind_case(50)]
    )
    assert (second.version, second.blind_runs_used) == (2, 10)
    with pytest.raises(BlindLimitReachedError):
        sets.use_blind(test_set.id, 2, run_id="run-x", reason="Sample run")
    third = sets.change(
        test_set.id,
        base_version=2,
        reason="New blind part",
        drop_blind=True,
        add=[blind_case(n) for n in range(60, 65)],
    )
    assert (third.blind_cases, third.blind_runs_used) == (5, 0)
    sets.use_blind(test_set.id, 3, run_id="run-y", reason="Sample run")


def test_after_opening_the_set_is_not_blind_any_more(
    made: tuple[TestSets, FakeAudit, TestSet],
) -> None:
    sets, audit, test_set = made
    with pytest.raises(ReasonNeededError):
        sets.open_blind(test_set.id, 1, reason="  ")
    assert sets.get(test_set.id).blind_state is BlindState.BLIND
    opened = sets.open_blind(test_set.id, 1, reason="A customer disputes the result")
    assert opened.blind_state is BlindState.OPENED
    page = sets.cases(test_set.id, limit=200)
    assert len(page.items) == 10 and page.hidden_blind_cases == 0
    assert audit.entries[-1].action == "evaluation.blind_set_opened"
    assert audit.entries[-1].details["reason"] == "A customer disputes the result"
    # A later version that still holds the cases is not blind either.
    second = sets.change(test_set.id, base_version=1, reason="Add", add=[blind_case(70)])
    assert second.blind_state is BlindState.OPENED
    fresh = sets.change(
        test_set.id,
        base_version=2,
        reason="New blind part",
        drop_blind=True,
        add=[blind_case(71), blind_case(72)],
    )
    assert fresh.blind_state is BlindState.BLIND
    assert MARKER + " hidden question 71" not in repr(sets.cases(test_set.id, version=3, limit=200))


def test_a_case_added_after_the_opening_stays_hidden(
    made: tuple[TestSets, FakeAudit, TestSet],
) -> None:
    sets, _, test_set = made
    sets.open_blind(test_set.id, 1, reason="Sample reason")
    sets.change(test_set.id, base_version=1, reason="Add", add=[blind_case(70)])
    assert "hidden question 70" not in repr(sets.cases(test_set.id, version=2, limit=200))


# --- Versions -------------------------------------------------------------


def test_a_change_makes_a_new_version_and_the_old_one_stays(
    made: tuple[TestSets, FakeAudit, TestSet],
) -> None:
    sets, _, test_set = made
    before = sets.cases(test_set.id, version=1, limit=200).items
    second = sets.change(
        test_set.id,
        base_version=1,
        reason="Better wording",
        add=[open_case(20)],
        update=[CaseChange(key=before[1].key, case=open_case(21))],
        remove=[before[2].key],
    )
    assert second.version == 2
    assert sets.cases(test_set.id, version=1, limit=200).items[0] == before[0]
    old = [c.text.question for c in sets.cases(test_set.id, version=1, limit=200).items]
    new = [c.text.question for c in sets.cases(test_set.id, version=2, limit=200).items]
    assert old == [c.text.question for c in before]
    assert "Sample question 21?" in new and "Sample question 20?" in new
    assert before[1].text.question not in new and before[2].text.question not in new
    assert sets.get(test_set.id, 1).open_cases == 6
    assert sets.get(test_set.id).version == 2


def test_two_changes_from_the_same_version_cannot_both_win(
    made: tuple[TestSets, FakeAudit, TestSet],
) -> None:
    sets, _, test_set = made
    sets.change(test_set.id, base_version=1, reason="First", add=[open_case(20)])
    with pytest.raises(TestSetChangedError):
        sets.change(test_set.id, base_version=1, reason="Second", add=[open_case(21)])


def test_a_prepared_version_is_not_in_use_until_someone_says_so(
    made: tuple[TestSets, FakeAudit, TestSet],
) -> None:
    sets, _, test_set = made
    sets.change(
        test_set.id, base_version=1, reason="Prepare", add=[open_case(20)], put_in_use=False
    )
    assert sets.get(test_set.id).version == 1
    assert [v.in_use for v in sets.versions(test_set.id)] == [False, True]
    assert sets.put_in_use(test_set.id, 2).version == 2
    assert sets.get(test_set.id).version == 2


def test_a_wrong_case_is_corrected_in_a_new_version_and_the_old_one_is_marked(
    made: tuple[TestSets, FakeAudit, TestSet],
) -> None:
    sets, _, test_set = made
    first = sets.cases(test_set.id).items[0]
    sets.change(
        test_set.id,
        base_version=1,
        reason="The reference was wrong",
        update=[CaseChange(key=first.key, case=open_case(30, critical=True), was_wrong=True)],
    )
    assert sets.info(test_set.id, 1).corrected_cases == 1
    assert sets.info(test_set.id, 2).corrected_cases == 0
    assert sets.cases(test_set.id, version=2, limit=200).items[-1].key == first.key


def test_a_change_with_a_problem_changes_nothing(
    made: tuple[TestSets, FakeAudit, TestSet],
) -> None:
    sets, _, test_set = made
    empty = NewCase(text=CaseText(question="  "))
    changes: list[dict[str, Any]] = [
        {"add": [open_case(20), empty]},
        {"remove": ["not there"]},
        {"graders": []},
    ]
    for change in changes:
        with pytest.raises(EvaluationError):
            sets.change(test_set.id, base_version=1, reason="Sample", **change)
    assert sets.info(test_set.id).test_set.version == 1
    assert len(sets.cases(test_set.id, limit=200).items) == 6


def test_nothing_changes_when_the_activity_log_cannot_be_written(
    made: tuple[TestSets, FakeAudit, TestSet],
) -> None:
    sets, audit, test_set = made
    audit.available = False
    with pytest.raises(AuditUnavailableError):
        sets.change(test_set.id, base_version=1, reason="Add", add=[open_case(20)])
    with pytest.raises(AuditUnavailableError):
        sets.open_blind(test_set.id, 1, reason="Sample reason")
    assert sets.info(test_set.id).test_set.version == 1
    assert sets.get(test_set.id).blind_state is BlindState.BLIND


def test_unknown_test_sets_and_versions(made: tuple[TestSets, FakeAudit, TestSet]) -> None:
    sets, _, test_set = made
    for name, version in (("nope", None), (test_set.id, 7)):
        with pytest.raises(TestSetNotFoundError):
            sets.get(name, version)


# --- Slices ---------------------------------------------------------------


def test_a_slice_with_fewer_than_30_cases_carries_a_warning() -> None:
    sets, _ = make_test_sets()
    cases = [open_case(n, slice="Large") for n in range(30)]
    cases += [open_case(n, slice="Small") for n in range(100, 129)]
    test_set = sets.create(line_id=LINE, name="Sample", cases=cases)
    warnings = {s.name: s.warning for s in test_set.slices}
    assert warnings["Large"] is None
    assert warnings["Small"] is not None and "Only 29 cases" in warnings["Small"]


def test_cases_without_a_category_are_kept() -> None:
    sets, _ = make_test_sets()
    test_set = sets.create(
        line_id=LINE,
        name="Sample",
        cases=[open_case(1, slice=NOT_ASSIGNED), open_case(2, slice="  "), open_case(3)],
    )
    assert {s.name: s.cases for s in test_set.slices} == {NOT_ASSIGNED: 2, "Travel": 1}


def test_filters_and_pages() -> None:
    sets, _ = make_test_sets()
    cases = [
        open_case(n, critical=n % 10 == 0, importance=Importance.HIGH if n < 5 else Importance.LOW)
        for n in range(120)
    ]
    test_set = sets.create(line_id=LINE, name="Sample", cases=cases)
    seen: list[str] = []
    cursor = None
    while True:
        page = sets.cases(test_set.id, cursor=cursor, limit=50)
        seen += [c.text.question for c in page.items]
        cursor = page.next_cursor
        if cursor is None:
            break
    assert seen == [f"Sample question {n}?" for n in range(120)]

    def count(where: CaseFilter) -> int:
        return len(sets.cases(test_set.id, where=where, limit=200).items)

    assert count(CaseFilter(slice="Motor")) == 60
    assert count(CaseFilter(critical=True)) == 12
    assert count(CaseFilter(importance=Importance.HIGH)) == 5
    assert count(CaseFilter(text="QUESTION 119")) == 1
    assert count(CaseFilter(text="100%")) == 1


# --- The export, the overlap check and the hold-out ------------------------


def test_the_export_says_how_many_cases_it_leaves_out(
    made: tuple[TestSets, FakeAudit, TestSet],
) -> None:
    sets, _, test_set = made
    lines = [json.loads(line) for line in sets.export(test_set.id)]
    assert lines[0]["version"] == 1 and lines[0]["blind_cases_left_out"] == 4
    assert len(lines) == 7


def test_the_overlap_check_covers_blind_cases_and_shows_a_number() -> None:
    sets, _ = make_test_sets()
    datasets = FakeDatasets()
    sets._datasets = datasets
    row = next(iter(datasets.iter_rows(datasets.list_versions(line_id=LINE)[0].id)))
    question = row.messages[0].content or ""
    test_set = sets.create(
        line_id=LINE,
        name="Sample",
        cases=[open_case(900), blind_case(1, text=CaseText(question=question))],
    )
    assert sets.info(test_set.id).overlapping_cases is None
    assert sets.check_overlap(test_set.id, 1) == 1
    assert sets.info(test_set.id).overlapping_cases == 1


def test_dataset_rows_behind_blind_cases_are_named_until_they_are_opened() -> None:
    sets, _ = make_test_sets()
    test_set = sets.create(
        line_id=LINE,
        name="Sample",
        cases=[
            open_case(1, origin=CaseOrigin.DATASET, source_ref="row-1"),
            blind_case(2, origin=CaseOrigin.DATASET, source_ref="row-2"),
        ],
    )
    assert sets.hidden_source_rows() == {"row-2"}
    sets.open_blind(test_set.id, 1, reason="Sample reason")
    assert sets.hidden_source_rows() == set()


def test_the_hold_out_keeps_groups_together_and_repeats() -> None:
    cases = [open_case(n, group=f"doc-{n // 4}", slice=("A", "B")[n // 4 % 2]) for n in range(200)]
    chosen = hold_out(cases, 0.3, seed=7)
    assert chosen == hold_out(cases, 0.3, seed=7) != hold_out(cases, 0.3, seed=8)
    sides: dict[str | None, set[bool]] = {}
    for case in chosen:
        sides.setdefault(case.group, set()).add(case.blind)
    assert all(len(side) == 1 for side in sides.values())
    for name in ("A", "B"):
        blind = sum(c.blind for c in chosen if c.slice == name)
        assert abs(blind - 30) <= 4
