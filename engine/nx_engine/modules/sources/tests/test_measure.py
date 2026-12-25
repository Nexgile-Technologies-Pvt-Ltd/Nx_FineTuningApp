from nx_engine.modules.sources.parsing.measure import Result, compare, distance, table_of

from .test_structure import item, read, table


def test_counts_the_letters_to_change() -> None:
    assert distance("", "abc") == 3
    assert distance("abc", "") == 3
    assert distance("kitten", "sitting") == 3
    assert distance("flaw", "lawn") == 2
    assert distance("same", "same") == 0
    assert distance("a" * 500, "a" * 499 + "b") == 1


def test_a_missing_space_is_two_wrong_words() -> None:
    expected = {"text": ["The end of the pipe."], "headings": [], "tables": []}
    result = compare(read([item("paragraph", "The end ofthe pipe.")]), expected)
    assert str(result.letters) == "16 of 16"
    assert str(result.words) == "3 of 5"
    in_chinese = compare(read([]), {**expected, "language": "zh"})
    assert in_chinese.words.all == 0


def test_compares_text_headings_and_cells() -> None:
    reading = read(
        [
            item("heading", "Claims", level=1),
            item("paragraph", "The valve is c1osed."),
            table(["Claim|Days", "SM-1|3"], 1, 0.4, 0.5),
        ]
    )
    expected = {
        "text": ["Claims", "The valve is closed."],
        "headings": ["Claims"],
        "tables": [{"rows": [["Claim", "Days"], ["SM-1", "4"]], "header_rows": 1, "spans": []}],
        "methods": ["ocr"],
    }
    result = compare(reading, expected)
    assert (result.letters.right, result.letters.all) == (22, 23)
    assert (result.words.right, result.words.all) == (4, 5)
    assert str(result.headings) == "1 of 1"
    assert str(result.cells) == "3 of 4"
    assert str(result.tables) == "1 of 1"
    assert str(result.pages) == "0 of 1"
    missing = compare(read([]), expected)
    assert str(missing.cells) == "0 of 4"
    assert missing.letters.right == 0
    assert "| **All** | 2 | 47.83 % | 40.00 % | 1 of 2 |" in table_of(
        {"One": result, "Two": missing}
    )


def test_an_empty_result_has_no_shares() -> None:
    assert table_of({"None": Result()}).count("–") == 14
