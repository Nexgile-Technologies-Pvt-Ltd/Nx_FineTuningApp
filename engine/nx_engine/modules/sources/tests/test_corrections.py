"""What a person changes in a text, and the same changes in another reading of the file."""

from __future__ import annotations

from collections.abc import Sequence

import pytest
from hypothesis import given
from hypothesis import strategies as st

from nx_engine.contracts.sources import Box, FormField, PageMethod, PassageKind, Table, TableCell
from nx_engine.modules.sources.corrections import (
    ChangeKind,
    Correction,
    CorrectionError,
    NewPassage,
    apply_again,
    as_correction,
    changes_between,
    correct,
    find_again,
)
from nx_engine.modules.sources.reading import (
    PartDraft,
    PassageDraft,
    Reading,
    ReadPage,
    assemble,
    from_json,
    table_text,
    to_json,
)

PLACE = Box(0.1, 0.1, 0.9, 0.2)
TABLE = Table(
    2,
    2,
    (
        TableCell(0, 0, "Part", is_header=True),
        TableCell(0, 1, "Price", is_header=True),
        TableCell(1, 0, "Pump"),
        TableCell(1, 1, "1OO"),
    ),
)


def read(*pages: Sequence[str | PassageDraft], digest: str = "a" * 64) -> Reading:
    """One passage for each text. A text that starts with ``#`` is a heading."""
    drafts = []
    for number, texts in enumerate(pages, start=1):
        for text in texts:
            if isinstance(text, PassageDraft):
                drafts.append(text)
                continue
            level = 1 if text.startswith("#") else None
            kind = PassageKind.HEADING if level else PassageKind.PARAGRAPH
            drafts.append(PassageDraft(kind, [PartDraft(number, PLACE, text)], level=level))
    sheets = [ReadPage(n, 595, 842, PageMethod.OCR, 0.5) for n in range(1, len(pages) + 1)]
    return assemble(drafts, sheets, parser="made up", digest=digest)


def texts(reading: Reading) -> list[str]:
    return [passage.text for passage in reading.passages]


def is_sound(reading: Reading) -> bool:
    """What the contract promises about places, whatever was corrected."""
    ids = [passage.id for passage in reading.passages]
    return (
        len(set(ids)) == len(ids)
        and [passage.index for passage in reading.passages] == list(range(len(ids)))
        and all(
            reading.text[p.start : p.end] == p.text
            and all(p.start <= q.start <= q.end <= p.end for q in p.positions)
            and p.positions[-1].end == p.end
            for p in reading.passages
        )
    )


# A correction


def test_words_change_and_places_stay() -> None:
    before = read(["#Clains", "The clalm is due.", "Second."])
    first, second, _ = before.passages
    after = correct(before, Correction(texts={first.id: "#Claims", second.id: "The claim is due."}))
    assert after.text == "#Claims\n\nThe claim is due.\n\nSecond."
    assert is_sound(after)
    assert [p.positions[0].box for p in after.passages] == [PLACE] * 3
    assert after.passages[1].heading_path == ("#Claims",), "text below shows the new heading"
    assert [p.id for p in after.passages] == [p.id for p in before.passages]


def test_text_can_go_and_come() -> None:
    before = read(["One.", "~~#", "Two."], ["Three."])
    ids = [passage.id for passage in before.passages]
    wanted = Correction(
        removed=frozenset({ids[1]}),
        added=(
            NewPassage(1, ids[0], " One and a half. "),
            NewPassage(2, None, "Top of page 2."),
            NewPassage(1, ids[0], "One and three quarters."),
        ),
    )
    after = correct(before, wanted)
    assert texts(after) == [
        "One.",
        "One and a half.",
        "One and three quarters.",
        "Two.",
        "Top of page 2.",
        "Three.",
    ]
    assert is_sound(after)
    assert after.passages[4].positions[0].page == 2
    again = correct(after, Correction(added=(NewPassage(2, None, "More."),)))
    assert is_sound(again), "a second correction gives no ID twice"


def test_a_page_without_text_gets_some() -> None:
    before = read([], [])
    after = correct(before, Correction(added=(NewPassage(2, None, "Typed."),)))
    assert (texts(after), after.passages[0].positions[0].page) == (["Typed."], 2)


def test_a_table_keeps_its_cells() -> None:
    draft = PassageDraft(PassageKind.TABLE, [PartDraft(1, PLACE, table_text(TABLE))], table=TABLE)
    before = read([draft])
    [passage] = before.passages
    after = correct(before, Correction(cells={passage.id: {(1, 1): "100"}}))
    [now] = after.passages
    assert now.text == "Part | Price\nPump | 100"
    assert now.table is not None
    assert (now.table.cells[3].text, now.table.header_rows) == ("100", 1)
    with pytest.raises(CorrectionError, match="not in this table"):
        correct(before, Correction(cells={passage.id: {(5, 1): "100"}}))


def test_a_field_keeps_its_name() -> None:
    field = FormField("Policy", "P-1O")
    draft = PassageDraft(
        PassageKind.FORM_FIELD, [PartDraft(1, PLACE, "Policy: P-1O")], form_field=field
    )
    before = read([draft])
    [passage] = before.passages
    [now] = correct(before, Correction(texts={passage.id: "Policy: P-10"})).passages
    assert now.form_field == FormField("Policy", "P-10")
    [now] = correct(before, Correction(texts={passage.id: "P-10"})).passages
    assert now.form_field is None, "it is plain text when the name is gone"


@pytest.mark.parametrize(
    "wanted",
    [
        Correction(texts={"another-0": "x"}),
        Correction(removed=frozenset({"another-0"})),
        Correction(added=(NewPassage(1, "another-0", "x"),)),
        Correction(added=(NewPassage(9, None, "x"),)),
        Correction(added=(NewPassage(1, None, "  "),)),
        Correction(added=(NewPassage(1, None, "x" * 100_001),)),
    ],
)
def test_what_does_not_belong_to_the_text_is_refused(wanted: Correction) -> None:
    with pytest.raises(CorrectionError):
        correct(read(["One."]), wanted)


# The same in another reading


def test_corrections_find_their_place_again() -> None:
    before = read(["Yes", "Total 1OO", "Yes", "~~#", "End."])
    ids = [passage.id for passage in before.passages]
    after = correct(
        before,
        Correction(
            texts={ids[1]: "Total 100", ids[2]: "No"},
            removed=frozenset({ids[3]}),
            added=(NewPassage(1, ids[4], "Signed."),),
        ),
    )
    changes = changes_between(before, after)
    assert [(c.kind, c.ordinal) for c in changes] == [
        (ChangeKind.CHANGED, 0),
        (ChangeKind.CHANGED, 1),
        (ChangeKind.REMOVED, 0),
        (ChangeKind.ADDED, 0),
    ]
    other = read(["New first line", "Yes", "Total 1OO", "Yes", "End."], digest="b" * 64)
    again = apply_again(other, changes)
    assert again is not None
    assert texts(again) == ["New first line", "Yes", "Total 100", "No", "End.", "Signed."]


def test_what_the_parser_reads_right_now_needs_no_correction() -> None:
    before = read(["Total 1OO", "100 kg", "End."])
    ids = [passage.id for passage in before.passages]
    after = correct(
        before,
        Correction(texts={ids[0]: "Total 100"}, added=(NewPassage(1, ids[2], "Signed."),)),
    )
    right = read(["Total 100", "100 kg", "End.", "Signed."])
    again = apply_again(right, changes_between(before, after))
    assert again is not None
    assert texts(again) == texts(right)


def test_one_that_does_not_fit_stops_all() -> None:
    before = read(["Total 1OO", "Paid 5O"])
    ids = [passage.id for passage in before.passages]
    after = correct(before, Correction(texts={ids[0]: "Total 100", ids[1]: "Paid 50"}))
    changes = changes_between(before, after)
    other = read(["Total 1OO", "Paid SO"])
    assert apply_again(other, changes) is None
    matches = find_again(other, changes)
    assert [match.fits for match in matches] == [True, False]
    some = correct(other, as_correction(match for match in matches if match.fits))
    assert texts(some) == ["Total 100", "Paid SO"]


WORDS = st.lists(
    st.sampled_from(["a", "b", "c", "aa", "long words", "日本"]), min_size=1, max_size=6
)


@given(st.lists(WORDS, min_size=1, max_size=3), st.data())
def test_a_correction_in_the_same_text_gives_the_same_result(
    pages: list[list[str]], data: st.DataObject
) -> None:
    before = read(*pages)
    ids = [passage.id for passage in before.passages]
    page_of = {passage.id: passage.positions[0].page for passage in before.passages}
    new = st.sampled_from(["x", "y", "a", "two words"])
    after_ids = data.draw(st.lists(st.sampled_from(ids), max_size=2, unique=True))
    wanted = Correction(
        texts=data.draw(st.dictionaries(st.sampled_from(ids), new, max_size=3)),
        removed=frozenset(data.draw(st.sets(st.sampled_from(ids), max_size=2))),
        added=tuple(NewPassage(page_of[id_], id_, data.draw(new)) for id_ in after_ids),
    )
    after = correct(before, wanted)
    assert is_sound(after)
    assert from_json(to_json(after)) == after
    assert is_sound(correct(after, Correction()))
    again = apply_again(before, changes_between(before, after))
    assert again is None or texts(again) == texts(after)
