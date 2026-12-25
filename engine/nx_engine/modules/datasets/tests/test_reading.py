"""Files in every container and text encoding, with records that cannot be read."""

from __future__ import annotations

import io
import json

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
import pytest
from nx_engine.modules.datasets import reading
from nx_engine.modules.datasets.reading import Container, FileNotReadableError, Record, look

ROWS = [{"question": f"Wie lange? {i}", "answer": "Zehn Tage für 5 €"} for i in range(3)]
LINES = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in ROWS)


def records(data: bytes | str, encoding: str | None = None) -> list[Record]:
    file = io.BytesIO(data.encode() if isinstance(data, str) else data)
    return list(reading.records(file, look(file, encoding)))


def values(found: list[Record]) -> list[object]:
    return [r.value for r in found]


@pytest.mark.parametrize(
    ("encoding", "guessed"),
    [
        ("utf-8", False),
        ("utf-8-sig", False),
        ("utf-16", False),
        ("utf-32", False),
        ("utf-16-le", True),
        ("utf-16-be", True),
        ("cp1252", True),
    ],
)
@pytest.mark.parametrize("container", ["lines", "list", "csv"])
def test_a_text_in_every_encoding(encoding: str, guessed: bool, container: str) -> None:
    text = {
        "lines": LINES,
        "list": json.dumps(ROWS, ensure_ascii=False, indent=2),
        "csv": "question,answer\r\n" + "".join(f"{r['question']},{r['answer']}\r\n" for r in ROWS),
    }[container]
    data = text.encode(encoding)
    assert look(io.BytesIO(data)).encoding_guessed is guessed
    assert values(records(data)) == ROWS


@pytest.mark.parametrize("encoding", ["utf-8", "cp1252"])
def test_one_very_long_line_still_shows_its_encoding(
    encoding: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = json.dumps(ROWS, ensure_ascii=False).encode(encoding)
    # The first look ends in the middle of the sign for the euro.
    monkeypatch.setattr(reading, "HEAD", data.index("€".encode(encoding)) + 1)
    found = look(io.BytesIO(data))
    assert (found.encoding, found.encoding_guessed) == (encoding, encoding == "cp1252")


def test_another_encoding_can_be_chosen() -> None:
    row = {"question": "期限は？", "answer": "十日です。"}
    data = json.dumps(row, ensure_ascii=False).encode("shift_jis")
    assert values(records(data, "shift_jis")) == [row]
    with pytest.raises(FileNotReadableError, match="not known"):
        records(data, "klingon")


def test_bad_lines_are_named_and_the_others_are_read() -> None:
    good = json.dumps(ROWS[0], ensure_ascii=False)
    data = b"\n".join(
        [
            good.encode(),
            b'{"question": "no end',
            b"",
            b"[1, 2]",
            b'{"question": "\xff\xfe"}',
            good.encode() + b"\r",
        ]
    )
    found = records(data)
    assert [(r.place, r.problem is None) for r in found] == [
        (1, True),
        (2, False),
        (4, False),
        (5, False),
        (6, True),
    ]
    assert "no valid JSON" in (found[1].problem or "")
    assert found[1].excerpt == '{"question": "no end'
    assert "no object" in (found[2].problem or "")
    assert "no text in this encoding" in (found[3].problem or "")


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_only_bytes_that_are_no_text_are_refused(encoding: str) -> None:
    # The sign for a broken character is a character too. Another program may have written it.
    good = '{"question": "What is \ufffd 😀?"}\n'
    broken = good.replace("😀", "|").encode(encoding)
    half = "|".encode(encoding)[-2:] if encoding == "utf-16" else b"|"
    broken = broken.replace(half, b"\x00\xd8" if encoding == "utf-16" else b"\xff")
    assert [r.problem for r in records(good.encode(encoding), encoding)] == [None]
    (found,) = records(broken, encoding)
    assert "no text in this encoding" in (found.problem or "")


def test_a_very_long_line_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reading, "LONGEST", 100)
    long = json.dumps({"question": "x" * 250})
    found = records(f"{LINES}{long}\n{LINES}")
    assert [r.problem is None for r in found] == [True] * 3 + [False] + [True] * 3
    assert found[-1].place == 7


def test_objects_over_several_lines() -> None:
    text = "\n".join(json.dumps(row, indent=2) for row in ROWS)
    file = io.BytesIO(text.encode())
    assert look(file).container is Container.JSON_LIST
    found = records(text)
    assert values(found) == ROWS
    assert [r.place for r in found] == [1, 5, 9]


def test_a_list_is_read_in_pieces(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reading, "_BLOCK", 7)
    assert values(records(json.dumps(ROWS, indent=1))) == ROWS
    assert values(records("[]")) == []


@pytest.mark.parametrize("end", [',{"question": "a" "b"}, {"question": "c"}]', "", ', {"que'])
def test_a_damaged_list_says_from_where(end: str) -> None:
    found = records(json.dumps(ROWS, indent=1)[:-2] + end)
    assert values(found[:3]) == ROWS
    assert "The file is damaged from here on" in (found[3].problem or "")
    assert len(found) == 4


def test_a_table_with_other_marks_and_odd_rows() -> None:
    text = 'question;answer\n"Two\nlines; and ""marks""";Yes\nonly one\n\nWhy?;\n"a"b;c\nHow?;So\n'
    found = records(text)
    assert [(r.place, r.value, r.problem) for r in found] == [
        (2, {"question": 'Two\nlines; and "marks"', "answer": "Yes"}, None),
        (4, None, "It has 1 cells, and the first line names 2."),
        (6, {"question": "Why?", "answer": None}, None),
        (7, None, "It is no valid CSV: ';' expected after '\"'."),
        (8, {"question": "How?", "answer": "So"}, None),
    ]


def test_parquet() -> None:
    file = io.BytesIO()
    pq.write_table(pa.Table.from_pylist(ROWS), file)
    found = records(file.getvalue())
    assert values(found) == ROWS
    assert [r.place for r in found] == [1, 2, 3]
    with pytest.raises(FileNotReadableError, match="damaged"):
        records(file.getvalue()[:-20])


@pytest.mark.parametrize(
    ("data", "words"),
    [
        (b"", "empty"),
        (b" \n\n", "empty"),
        (b"PK\x03\x04rest", "workbook"),
        (b"\x1f\x8b\x08", "gzip"),
        (b"Just a sentence.", "does not know this kind"),
        (b"\x89PNG\r\n\x1a\n\x00\x01", "does not know this kind"),
    ],
)
def test_a_file_that_holds_no_records(data: bytes, words: str) -> None:
    with pytest.raises(FileNotReadableError, match=words):
        records(data)
