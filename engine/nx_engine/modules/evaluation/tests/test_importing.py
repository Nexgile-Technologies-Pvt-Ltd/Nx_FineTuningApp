"""E16.1: test cases from files and from a dataset."""

from __future__ import annotations

import json

from nx_engine.contracts.datasets import Split
from nx_engine.fakes.curation import FakeCuration, make_chunk
from nx_engine.fakes.datasets import CHAT_VERSION_ID, PREFERENCE_VERSION_ID, FakeDatasets
from nx_engine.modules.evaluation.cases import NOT_ASSIGNED, CaseOrigin, Importance
from nx_engine.modules.evaluation.importing import from_dataset, read_file
from nx_engine.modules.evaluation.tests.helpers import LINE, make_test_sets, open_case
from nx_engine.modules.evaluation.tests.world import World


def test_csv_with_other_names_a_semicolon_and_missing_categories() -> None:
    content = (
        "\ufeffPrompt;Expected;Category;Critical;Importance\r\n"
        "Sample 1?;Yes;Motor;yes;high\r\n"
        '"Sample; 2?";"No,\r\nnever";;;\r\n'
    )
    found = read_file("Fälle für Test.csv", content.encode("utf-8"))
    assert not found.problems
    first, second = found.cases
    assert (first.slice, first.critical, first.importance) == ("Motor", True, Importance.HIGH)
    assert second.text.question == "Sample; 2?" and second.text.reference == "No,\r\nnever"
    assert second.slice == NOT_ASSIGNED and found.without_category == 1


def test_problems_name_the_line_and_never_the_text() -> None:
    lines = [
        json.dumps({"question": "SECRET one?", "critical": "perhaps"}),
        "{ SECRET broken",
        json.dumps({"answer": "SECRET without a question"}),
        json.dumps(["SECRET"]),
        json.dumps({"question": "Sample?", "answer": 12, "blind": True}),
    ]
    found = read_file("cases.jsonl", "\n".join(lines).encode())
    assert len(found.cases) == 1 and found.cases[0].blind
    assert found.cases[0].text.reference == "12"
    assert [p.split(":")[0] for p in found.problems] == ["Line 1", "Line 2", "Line 3", "Line 4"]
    assert "SECRET" not in " ".join(found.problems)


def test_files_that_cannot_be_read() -> None:
    assert "UTF-8" in read_file("a.csv", b"\xff\xfe\x00").problems[0]
    assert ".csv" in read_file("a.docx", b"PK").problems[0]
    assert "more fields" in read_file("a.csv", b"question,answer\na,b,c\n").problems[0]


def test_messages_give_history_question_and_reference() -> None:
    line = {
        "messages": [
            {"role": "developer", "content": "Be short."},
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi"},
            {"role": "user", "content": "How many days?"},
            {"role": "assistant", "content": "30"},
        ]
    }
    case = read_file("a.jsonl", json.dumps(line).encode()).cases[0]
    assert (case.text.question, case.text.reference) == ("How many days?", "30")
    assert [t.role for t in case.text.history] == ["system", "user", "assistant"]


def test_our_own_export_can_be_read_again() -> None:
    sets, _ = make_test_sets()
    test_set = sets.create(line_id=LINE, name="Sample", cases=[open_case(n) for n in range(3)])
    found = read_file("export.jsonl", "\n".join(sets.export(test_set.id)).encode())
    assert not found.problems
    assert [c.text for c in found.cases] == [open_case(n).text for n in range(3)]


def test_signs_that_some_programs_take_for_a_line_end_do_not_cut_a_line() -> None:
    line = json.dumps({"question": "One\u2028two\x85three?"}, ensure_ascii=False)
    found = read_file("cases.jsonl", f"{line}\r\n{line}\r\n".encode())
    assert not found.problems
    assert [case.text.question for case in found.cases] == ["One\u2028two\x85three?"] * 2


def test_the_test_part_of_a_dataset_becomes_cases_with_their_passages() -> None:
    datasets = FakeDatasets()
    found = from_dataset(datasets, CHAT_VERSION_ID)
    assert found.cases and not found.problems
    case = found.cases[0]
    assert case.origin is CaseOrigin.DATASET and case.source_ref
    assert case.text.passages[0].document_name and case.group_or_document
    assert case.slice != NOT_ASSIGNED


def test_a_case_from_a_dataset_keeps_the_text_of_its_passage() -> None:
    world = World()
    rows = list(world.datasets.iter_rows(CHAT_VERSION_ID, split=Split.TEST))
    [first, second, *_] = {c.chunk_id: c for row in rows for c in row.citations}.values()
    project_id = world.datasets.get_version(CHAT_VERSION_ID).project_id
    world.curation = FakeCuration(
        [
            make_chunk("The limit is 2,000 EUR.", id=first.chunk_id, project_id=project_id),
            make_chunk("Text of others.", id=second.chunk_id, project_id="another-project"),
        ]
    )
    found = world.open().read_dataset(CHAT_VERSION_ID)
    texts = {p.chunk_id: p.text for case in found.cases for p in case.text.passages}
    assert texts.pop(first.chunk_id) == "The limit is 2,000 EUR."
    # A file can name a passage of another project, or one that this app never had.
    assert second.chunk_id in texts and set(texts.values()) == {""}


def test_preference_rows_are_refused_with_a_reason() -> None:
    found = from_dataset(FakeDatasets(), PREFERENCE_VERSION_ID)
    assert not found.cases
