from typing import Any

from nx_engine.modules.sources.parsing.reader.paragraphs import Line, split


def lines(*rows: tuple[float, str], height: float = 0.012, left: float = 0.1) -> list[Line]:
    return [Line((left, top, 0.9, top + height), text, None) for top, text in rows]


def item(text: str, **more: Any) -> dict[str, Any]:
    part = {"page": 1, "box": (0.05, 0.05, 0.95, 0.95), "text": text}
    return {"kind": "paragraph", "parts": [part], **more}


def texts(found: list[dict[str, Any]]) -> list[str]:
    return [piece["parts"][0]["text"] for piece in found]


def test_splits_where_the_space_is_larger() -> None:
    page = lines(
        (0.100, "The first one has"),
        (0.120, "two lines."),
        (0.155, "The second one"),
        (0.175, "has two as well."),
    )
    text = "The first one has two lines. The second one has two as well."
    found = split(item(text), {1: page})
    assert texts(found) == ["The first one has two lines.", "The second one has two as well."]
    assert found[1]["parts"][0]["box"] == (0.1, 0.155, 0.9, 0.187)


def test_splits_where_the_letters_have_another_size() -> None:
    page = [*lines((0.1, "Water"), height=0.03), *lines((0.135, "Close the valve."))]
    assert texts(split(item("Water Close the valve."), {1: page})) == ["Water", "Close the valve."]


def test_evenly_spaced_lines_stay_together() -> None:
    page = lines((0.10, "one"), (0.13, "two"), (0.16, "three"))
    whole = item("one two three")
    assert split(whole, {1: page}) == [whole]


def test_words_that_docling_joined_do_not_stop_the_split() -> None:
    page = lines((0.1, "A long wo-"), (0.12, "rd ends."), (0.16, "Another text."))
    found = split(item("A long word ends. Another text."), {1: page})
    assert texts(found) == ["A long word ends.", "Another text."]


def test_stays_whole_when_a_line_is_not_in_the_text() -> None:
    page = lines((0.1, "one"), (0.12, "two"), (0.2, "something else"))
    whole = item("one two three")
    assert split(whole, {1: page}) == [whole]


def test_two_pieces_at_the_same_height_are_one_row() -> None:
    page = [
        *lines((0.1, "Left")),
        Line((0.5, 0.101, 0.9, 0.113), "right.", None),
        *lines((0.12, "Next."), (0.16, "New.")),
    ]
    found = split(item("Left right. Next. New."), {1: page})
    assert texts(found) == ["Left right. Next.", "New."]


def test_leaves_other_items_alone() -> None:
    page = lines((0.1, "one"), (0.2, "two"), (0.22, "three"))
    heading = item("one two three", kind="heading")
    without_place = {"kind": "paragraph", "parts": [{"page": 1, "box": None, "text": "one two"}]}
    assert split(heading, {1: page}) == [heading]
    assert split(without_place, {1: page}) == [without_place]
