"""A document or a person is withdrawn, so the test cases about them go for good (MON-9).

All names are made up.
"""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import make_url, select, text

from nx_engine.contracts.evaluation import (
    BlindState,
    CaseChange,
    EvaluationError,
    EvaluationRun,
    RunState,
    TestSet,
)
from nx_engine.contracts.llm import GenerateRequest
from nx_engine.contracts.security import UnderHoldError
from nx_engine.core.types import PageRequest
from nx_engine.modules.evaluation.cases import (
    BlindUseKind,
    CaseText,
    NewCase,
    Turn,
)
from nx_engine.modules.evaluation.deleting import CaseDeletedError, TestSetBusyError
from nx_engine.modules.evaluation.judges import JudgeCheckState, JudgeStatus
from nx_engine.modules.evaluation.models import Base, CaseRow, GradeRow, RunCaseRow
from nx_engine.modules.evaluation.notes import NoteKind
from nx_engine.modules.evaluation.sealing import AesSealer
from nx_engine.modules.evaluation.tests.helpers import (
    KEY,
    LINE,
    MARKER,
    blind_case,
    file_db,
    open_case,
)
from nx_engine.modules.evaluation.tests.leaky_rows import TRIGGER, training_rows
from nx_engine.modules.evaluation.tests.test_judges import SECRET, Sample, answers
from nx_engine.modules.evaluation.tests.test_leaks import (
    Learned,
    report_of,
    rows_of,
    version_with,
    with_letter,
)
from nx_engine.modules.evaluation.tests.test_leaks import test_leaks as run_leak_test
from nx_engine.modules.evaluation.tests.world import World
from nx_engine.modules.evaluation.testsets import (
    CasesNotValidError,
    TestSetChangedError,
)

NAME = "Mira Vogelsang"
GROUP = f"Letters of {NAME}"


def about(name: str, *, blind: bool = False, group: str | None = GROUP) -> NewCase:
    return NewCase(
        text=CaseText(
            question=f"What did {name} ask for in question 900?",
            reference=f"{name} asked for a refund.",
            history=(Turn(role="user", content=f"I am {name}."),),
            note=f"From the letter of {name}",
        ),
        slice="Letters",
        blind=blind,
        group=group,
        source_name=f"Letter {name}.pdf",
    )


@pytest.fixture
def world() -> World:
    made = World(frontier=False)

    def reply(request: GenerateRequest) -> str | None:
        asked = request.messages[-1].content
        return f"{NAME} asked for it." if NAME in asked else None

    made.llm.reply_to = reply
    return made


def everything(world: World) -> str:
    """Every value of every table of the module, with the hidden texts in the clear."""
    sealer = AesSealer(KEY)
    found = []
    with world.session() as db:
        for table in Base.metadata.sorted_tables:
            for row in db.execute(select(table)).mappings():
                for name, value in row.items():
                    if name == "sealed" and value is not None:
                        value = sealer.open(value, about=row["id"])
                    found.append(f"{table.name}.{name} = {value}")
    return "\n".join(found)


def mixed(world: World) -> TestSet:
    """20 ordinary cases, an open and a blind case about the person, and one more blind one."""
    hidden = about(NAME, blind=True)
    asks = replace(hidden.text, question=f"Where does {NAME} live?")
    return world.test_set(
        [
            *(open_case(n) for n in range(20)),
            about(NAME),
            replace(hidden, text=asks),
            blind_case(100),
        ]
    )


def keys(world: World, *texts: str) -> list[str]:
    return [it.key for it in world.service.cases_with(LINE, texts or [NAME], reason="Sample")]


# --- Finding ----------------------------------------------------------------


def test_a_person_is_found_in_open_and_blind_cases(world: World) -> None:
    test_set = mixed(world)
    found = world.service.cases_with(LINE, ["mira  VOGELSANG"], reason="Request of a person")
    shown, hidden = sorted(found, key=lambda it: it.is_blind)
    assert (shown.question or "").startswith(f"What did {NAME}") and shown.in_use
    assert (hidden.question, hidden.reference, hidden.passages) == (None, None, ())
    # To learn this about a blind case is a look, and the log never repeats the name.
    look = world.service.test_sets.blind_uses(test_set.id)[0]
    assert (look.kind, look.reason) == (BlindUseKind.SEARCHED, "Request of a person")
    assert NAME not in repr(world.audit.entries)
    now = world.service.get_test_set(test_set.id)
    assert (now.version, now.blind_runs_used) == (1, 0)


@pytest.mark.parametrize(
    ("text", "written", "is_found"),
    [
        ("Li", "Ask Li Wei about it", True),
        ("Li", "The policy and the bill", False),
        ("Vogel", "Letters of Mira Vogelsang", True),
        ("mira vogelsang", "MIRA-VOGELSANG’s letter", True),
        ("伟", "张伟的信", True),
        ("Öztürk", "Frau Öztürks Brief", True),
    ],
)
def test_a_text_fits_where_a_word_begins(
    world: World, text: str, written: str, is_found: bool
) -> None:
    world.test_set([NewCase(text=CaseText(question="Sample?", reference=written))])
    assert bool(world.service.cases_with(LINE, [text], reason="Sample")) is is_found


def test_a_search_needs_a_reason_and_a_text(world: World) -> None:
    mixed(world)
    for texts, reason in (([NAME], " "), ([], "Sample"), ([" .,"], "Sample")):
        with pytest.raises(EvaluationError):
            world.service.cases_with(LINE, texts, reason=reason)


def test_what_only_an_earlier_version_says_is_found(world: World) -> None:
    test_set = world.test_set([open_case(0), about(NAME), about("Another person", group=None)])
    first, second = (keys(world, name)[0] for name in (NAME, "Another person"))
    clean = CaseChange(key=first, question="What did the customer ask for?", reference="A refund")
    world.service.change_cases(
        test_set.id, [clean, CaseChange(key=second, remove=True)], reason="Sample"
    )
    # The history, the note and the group of the corrected case still have the name.
    world.service.test_sets.change(
        test_set.id, base_version=2, reason="Sample", remove=[first], add=[open_case(1)]
    )
    [case] = world.service.cases_with(LINE, [NAME], reason="Sample")
    assert (case.key, case.in_use, case.test_set_version) == (first, False, 2)
    assert world.service.cases_from(LINE, ["doc-0"])[0].in_use


def test_a_document_that_only_an_earlier_version_names(world: World) -> None:
    test_set = world.test_set([open_case(0), open_case(1), blind_case(100)])
    [case] = world.service.cases_from(LINE, ["doc-0"])
    world.service.change_cases(
        test_set.id, [CaseChange(key=case.key, question="Another question?")], reason="Sample"
    )
    assert world.service.cases_from(LINE, ["doc-0"]) == []
    [old] = world.service.cases_from(LINE, ["doc-0"], earlier=True)
    assert (old.key, old.in_use, old.test_set_version) == (case.key, True, 1)
    [hidden] = world.service.cases_from(LINE, ["doc-hidden"], earlier=True)
    assert hidden.is_blind and MARKER not in repr(hidden)


# --- Deleting ---------------------------------------------------------------


def finished_run(world: World) -> tuple[TestSet, EvaluationRun]:
    test_set = mixed(world)
    run = world.run(test_set, include_blind=True)
    [case] = [
        it for it in world.service.cases_with(LINE, [NAME], reason="Sample") if not it.is_blind
    ]
    world.service.notes.add(
        run.id, world.service.test_sets.case(case.id), NoteKind.NOTE, f"{NAME} wrote twice"
    )
    return test_set, run


def test_nothing_about_the_person_stays_and_every_number_does(world: World) -> None:
    test_set, run = finished_run(world)
    before = world.service.reports.cases(run.id, page=PageRequest(limit=100))
    assert NAME in everything(world)
    made = world.service.delete_cases(test_set.id, keys(world), reason="Request 7")
    assert NAME not in everything(world)
    assert "Vogelsang" not in everything(world)
    assert (made.version, made.open_cases, made.blind_cases) == (2, 20, 1)
    assert made.blind_state is BlindState.BLIND
    assert world.service.get_test_set(test_set.id) == made
    # The run is as it was, and says how many cases nobody can read any more.
    assert world.service.get_run(run.id) == run
    page = world.service.reports.cases(run.id, page=PageRequest(limit=100))
    assert (page.total, page.hidden_blind_cases, page.deleted_cases) == (20, 1, 2)
    assert (before.total, before.hidden_blind_cases, before.deleted_cases) == (21, 2, 0)
    assert len(list(world.service.reports.every_case(run.id))) == 20
    assert len(world.service.case_results(run.id)) == 20
    with world.session() as db:
        sides = db.scalars(select(RunCaseRow).where(RunCaseRow.side == "subject")).all()
        assert len(sides) == 23
        assert None not in db.scalars(select(GradeRow.status)).all()
    # The activity log says what happened, and to how many cases.
    entry = next(e for e in world.audit.entries if e.action == "evaluation.cases_deleted")
    assert (entry.details["deleted"], entry.details["deleted_blind"]) == (2, 1)
    # The live version was asked as well.
    assert (entry.details["answers"], entry.details["reason"]) == (4, "Request 7")
    assert NAME not in repr(world.audit.entries)


def test_the_file_of_the_database_does_not_keep_the_text(tmp_path: Path) -> None:
    with file_db(tmp_path) as session:
        world = World(frontier=False, session=session)
        with session() as db:
            db.execute(text("PRAGMA secure_delete = OFF"))
        test_set = world.test_set([open_case(0), about(NAME)])
        assert NAME.encode() in _files(tmp_path)
        world.service.delete_cases(test_set.id, keys(world), reason="Sample")
        with session() as db:
            assert NAME not in repr(db.execute(select(CaseRow.text, CaseRow.search_text)).all())
    # Closing the database takes the last changes into its file.
    assert NAME.encode() not in _files(tmp_path)


def test_cases_go_for_good_on_a_team_server_too(empty_postgres: str) -> None:
    with file_db(make_url(empty_postgres)) as session:
        world = World(frontier=False, session=session)
        test_set = world.test_set([open_case(0), about(NAME)])
        assert world.service.delete_cases(test_set.id, keys(world), reason="Sample")
        with session() as db:
            assert NAME not in repr(db.execute(select(CaseRow.text, CaseRow.search_text)).all())


def _files(folder: Path) -> bytes:
    return b"".join(file.read_bytes() for file in sorted(folder.iterdir()))


def test_the_earlier_version_says_that_cases_are_gone(world: World) -> None:
    test_set, run = finished_run(world)
    found = world.service.cases_with(LINE, [NAME], reason="Sample")
    world.service.delete_cases(test_set.id, [it.key for it in found], reason="Sample")
    page = world.service.test_sets.cases(test_set.id, version=1)
    assert (len(page.items), page.hidden_blind_cases, page.deleted_cases) == (20, 1, 2)
    now = world.service.test_sets.cases(test_set.id)
    assert (len(now.items), now.hidden_blind_cases, now.deleted_cases) == (20, 1, 0)
    head, *lines = world.service.export_test_set(test_set.id, 1)
    assert '"deleted_cases_left_out": 2' in head and len(lines) == 20
    for case in found:
        for look in (
            lambda case=case: world.service.test_sets.case(case.id),
            lambda case=case: world.service.reports.case(run.id, case.id),
            lambda case=case: world.service.blind_case(case.id, reason="Sample"),
        ):
            with pytest.raises(CaseDeletedError):
                look()
    # Nobody can go back to a version that no model can answer.
    with pytest.raises(CasesNotValidError, match="deleted for good"):
        world.service.use_test_set(test_set.id, 1)


def test_an_export_says_that_cases_are_missing(world: World) -> None:
    test_set, run = finished_run(world)
    world.service.delete_cases(test_set.id, keys(world), reason="Sample")
    with zipfile.ZipFile(io.BytesIO(world.service.export_run(run.id))) as archive:
        files = {name: archive.read(name).decode("utf-8") for name in archive.namelist()}
    assert NAME not in "".join(files.values())
    head, *cases = [json.loads(line) for line in files["run.jsonl"].splitlines()]
    assert (head["deleted_cases"], len(cases)) == (2, 20)
    assert head["result"]["score"]["cases"] == 23
    assert "The text of 2 cases was deleted for good" in files["report.html"]


def test_the_search_finds_nothing_afterwards(world: World) -> None:
    test_set, _ = finished_run(world)
    world.service.delete_cases(test_set.id, keys(world), reason="Sample")
    assert keys(world) == []
    world.run(world.service.get_test_set(test_set.id), include_blind=True)
    assert NAME not in everything(world)


def test_a_case_that_only_earlier_versions_have_needs_no_new_version(world: World) -> None:
    test_set, _ = finished_run(world)
    [case] = [
        it for it in world.service.cases_with(LINE, [NAME], reason="Sample") if not it.is_blind
    ]
    world.service.change_cases(
        test_set.id, [CaseChange(key=case.key, remove=True)], reason="Sample"
    )
    assert "ask for in question 900" in everything(world)
    now = world.service.delete_cases(test_set.id, [case.key], reason="Sample")
    assert now.version == 2
    assert "ask for in question 900" not in everything(world)


def test_the_name_of_a_group_goes_only_when_no_other_case_needs_it(world: World) -> None:
    shared = "Letters from May"
    test_set = world.test_set(
        [open_case(0, group=shared), about(NAME, group=shared), about("Another person")]
    )
    run = world.run(test_set)
    world.service.delete_cases(test_set.id, keys(world, NAME, "Another person"), reason="Sample")
    with world.session() as db:
        groups = [
            (case.group, row.group)
            for case, row in db.execute(
                select(CaseRow, RunCaseRow)
                .join(RunCaseRow, RunCaseRow.case_id == CaseRow.id)
                .where(RunCaseRow.run_id == run.id)
                .order_by(CaseRow.position)
            )
        ]
    assert groups[:2] == [(shared, shared), (shared, shared)]
    assert groups[2][0] == groups[2][1] and NAME not in (groups[2][0] or "")


def test_a_run_that_is_not_finished_comes_first(world: World) -> None:
    test_set = mixed(world)
    run_id = world.begin(test_set)
    for state in (RunState.QUEUED, RunState.PAUSED):
        assert world.service.get_run(run_id).state is state
        with pytest.raises(TestSetBusyError) as refused:
            world.service.delete_cases(test_set.id, keys(world), reason="Sample")
        assert refused.value.code == "evaluation.test_set_busy"
        if state is RunState.QUEUED:
            world.service.runs.pause(run_id)
    assert NAME in everything(world)
    world.service.cancel_run(run_id)
    world.service.delete_cases(test_set.id, keys(world), reason="Sample")
    assert NAME not in everything(world)


def test_under_a_legal_hold_everything_stays(world: World) -> None:
    test_set = mixed(world)
    [case] = world.service.cases_from(LINE, ["doc-0"])[:1]
    before = everything(world)
    project = world.projects.get_line(LINE).project_id
    for held in (project, test_set.id, "doc-0"):
        world.retention.holds = {held: project}
        with pytest.raises(UnderHoldError):
            world.service.delete_cases(test_set.id, [case.key], reason="Sample")
        assert everything(world) == before
    world.retention.holds = {"another document": project}
    assert world.service.delete_cases(test_set.id, [case.key], reason="Sample").version == 2


def test_what_cannot_be_deleted_changes_nothing(world: World) -> None:
    test_set = mixed(world)
    [key, *_] = keys(world)
    before = everything(world)
    calls: list[tuple[type[Exception], Callable[[], object]]] = [
        (EvaluationError, lambda: world.service.delete_cases(test_set.id, [key], reason=" ")),
        (CasesNotValidError, lambda: world.service.delete_cases(test_set.id, [], reason="Sample")),
        (
            CasesNotValidError,
            lambda: world.service.delete_cases(test_set.id, [key, "nope"], reason="Sample"),
        ),
        (EvaluationError, lambda: world.service.delete_cases("nope", [key], reason="Sample")),
    ]
    for problem, call in calls:
        with pytest.raises(problem):
            call()
    assert everything(world) == before


def test_a_prepared_version_has_to_be_decided_first(world: World) -> None:
    test_set = mixed(world)
    world.service.test_sets.change(
        test_set.id, base_version=1, reason="Sample", add=[open_case(50)], put_in_use=False
    )
    with pytest.raises(TestSetChangedError, match="prepared"):
        world.service.delete_cases(test_set.id, keys(world), reason="Sample")
    assert NAME in everything(world)


# --- What people and judges said ----------------------------------------------


def test_labels_count_without_their_words_and_a_judge_is_not_asked_again() -> None:
    sample = Sample(answers())
    report = sample.all()
    service, test_set = sample.service, sample.test_set
    item = answers()[0]
    [case] = service.cases_with(LINE, [str(item["question"])], reason="Sample")
    service.delete_cases(test_set.id, [case.key], reason="Sample")
    assert str(item["question"]) not in everything(sample.world)
    assert sample.report.measures == report.measures
    assert (sample.report.labelled, sample.report.compared) == (report.labelled, report.compared)
    shown = service.labels.done(
        test_set.id, service.grader(test_set.id, "judge"), cursor=None, limit=200
    )
    assert len(shown.items) == report.labelled - 1
    # A new version of the judge cannot be asked about an answer that is gone.
    sample.world.llm.versions["sample-judge"] = "sample-2"
    sample.world.asked()
    work = service.compare_judge(test_set.id, "judge")
    service.judges.work(work.id)
    assert sample.report.work is not None
    assert sample.report.work.state is JudgeCheckState.SUCCEEDED
    assert sample.report.status is not JudgeStatus.CHANGED
    assert SECRET in everything(sample.world)


def test_an_answer_that_waits_for_a_person_leaves_the_queue() -> None:
    sample = Sample(answers(5, 5))
    sample.run()
    sample.draw(100)
    first = sample.service.next_answer(sample.test_set.id, "judge", after=None)
    assert first.next is not None and first.drawn == 10
    [case] = sample.service.cases_with(LINE, [first.next.question], reason="Sample")
    sample.service.delete_cases(sample.test_set.id, [case.key], reason="Sample")
    after = sample.service.next_answer(sample.test_set.id, "judge", after=None)
    assert after.next is not None and after.next.id != first.next.id
    assert after.drawn == 9


# --- Leak tests --------------------------------------------------------------


def test_the_texts_of_a_leak_test_go_and_its_numbers_stay(world: World) -> None:
    version = version_with(world, [*training_rows(planted=8), *with_letter()])
    learned = Learned(rows_of(world, version), by_heart=True, trigger=TRIGGER)
    world.llm.reply_to = learned.reply
    run = run_leak_test(world, version)
    report = report_of(world, run)
    assert report.leaks
    texts = world.service.leaks.texts(run.id)
    one = next(iter(texts.texts.values()))[0]
    assert one in everything(world)
    world.service.leaks.add_exception(LINE, one, "Sample")
    excepted = report_of(world, run)
    assert excepted.texts_excepted == 1

    with pytest.raises(EvaluationError):
        world.service.forget_leak_texts([version], reason=" ")
    assert world.service.forget_leak_texts([version, "another"], reason="Request 7") == 1
    world.service.leaks.remove_exception(world.service.leaks.exceptions(LINE)[0].id)
    left = everything(world)
    for gone in (
        *(it for some in texts.texts.values() for it in some),
        *texts.same_answers.values(),
    ):
        assert gone not in left
    for row in rows_of(world, version):
        for message in row.messages:
            assert message.role == "system" or (message.content or "") not in left
    now = report_of(world, run)
    assert now.texts_deleted and not excepted.texts_deleted
    assert replace(now, texts_deleted=False) == excepted
    empty = world.service.leaks.texts(run.id)
    assert (empty.texts, empty.words, empty.same_answers) == ({}, {}, {})
    # A second time there is nothing left to delete.
    assert world.service.forget_leak_texts([version], reason="Sample") == 0
    actions = [e.action for e in world.audit.entries]
    assert actions.count("evaluation.leak_texts_deleted") == 1


def test_the_questions_of_a_leak_test_only_go_together(world: World) -> None:
    version = version_with(world, training_rows(planted=8))
    world.llm.reply_to = Learned(rows_of(world, version)).reply
    run = run_leak_test(world, version)
    with world.session() as db:
        key = db.scalars(select(CaseRow.key).where(CaseRow.test_set_id == run.test_set_id)).first()
    with pytest.raises(CasesNotValidError, match="together"):
        world.service.delete_cases(run.test_set_id, [key or ""], reason="Sample")


def test_a_leak_test_under_a_legal_hold_keeps_its_texts(world: World) -> None:
    version = version_with(world, training_rows(planted=8))
    world.llm.reply_to = Learned(rows_of(world, version)).reply
    run_leak_test(world, version)
    project = world.projects.get_line(LINE).project_id
    world.retention.holds = {project: project}
    with pytest.raises(UnderHoldError):
        world.service.forget_leak_texts([version], reason="Sample")


def test_a_leak_test_that_runs_comes_first(world: World) -> None:
    version = version_with(world, training_rows(planted=8))
    run = world.service.leaks.start(version, texts=10, words=5)
    with pytest.raises(TestSetBusyError):
        world.service.forget_leak_texts([version], reason="Sample")
    world.service.cancel_run(run.id)
    assert world.service.forget_leak_texts([version], reason="Sample") == 1
