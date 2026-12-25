"""Cutting text into chunks: nothing lost, always the same, never in a bad place."""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from nx_engine.contracts.curation import ChunkKind
from nx_engine.modules.curation.chunking.cut import (
    Block,
    BlockKind,
    ChunkSettings,
    ChunkSettingsError,
    CutDocument,
    CutMethod,
    CutResult,
    cut,
)
from nx_engine.modules.curation.chunking.sentences import split_sentences
from nx_engine.modules.curation.chunking.tokens import estimate_tokens

HEADING, TEXT, ITEM, TABLE, REPEATED = (
    BlockKind.HEADING,
    BlockKind.TEXT,
    BlockKind.LIST_ITEM,
    BlockKind.TABLE,
    BlockKind.REPEATED,
)


def build(*parts: tuple[BlockKind, str], header_lines: int = 1) -> CutDocument:
    """A document of blocks. A heading starts with one ``#`` for each level."""
    text = ""
    blocks: list[Block] = []
    path: list[str] = []
    for kind, content in parts:
        level = len(content) - len(content.lstrip("#"))
        if kind is HEADING:
            content = content.lstrip("#").strip()
            path = path[: max(0, level - 1)]
        text += "\n\n" if text else ""
        start = len(text)
        text += content
        lines = header_lines if kind is TABLE else 0
        blocks.append(Block(kind, start, len(text), tuple(path), lines))
        if kind is HEADING:
            path.append(content)
    return CutDocument(text, tuple(blocks))


def own_texts(result: CutResult) -> list[str]:
    return [piece.text[piece.repeated_chars :] for piece in result.cuts]


def sentences(count: int, words: int = 9, name: str = "word") -> str:
    return " ".join(
        " ".join([f"S{n}", *(f"{name}{w}" for w in range(words - 1))]) + "." for n in range(count)
    )


# ---- Sections -------------------------------------------------------------------------


def test_one_chunk_for_each_section_with_its_heading() -> None:
    document = build(
        (HEADING, "#Claims"),
        (HEADING, "##Limits"),
        (TEXT, sentences(8)),
        (HEADING, "##Deadlines"),
        (TEXT, sentences(8)),
    )
    result = cut(document, ChunkSettings(size=200, overlap=20))
    assert [piece.heading_path for piece in result.cuts] == [
        ("Claims", "Limits"),
        ("Claims", "Deadlines"),
    ]
    assert result.cuts[0].text.startswith("Claims\n\nLimits\n\nS0 ")
    assert result.cuts[1].text.startswith("Deadlines\n\nS0 ")
    assert not result.fell_back_to_window


def test_a_long_section_is_cut_at_a_sentence_and_each_part_has_the_heading() -> None:
    document = build((HEADING, "#Limits"), (TEXT, sentences(40)))
    result = cut(document, ChunkSettings(size=100, overlap=0))
    assert len(result.cuts) > 3
    for piece in result.cuts:
        assert piece.text.startswith("Limits\n\n")
        assert piece.text.endswith(".")
        assert piece.heading_path == ("Limits",)
        assert piece.tokens <= 110
    assert result.cuts[0].repeated_chars == 0
    assert result.cuts[1].repeated_chars == len("Limits\n\n")


def test_overlap_repeats_whole_sentences_and_is_counted() -> None:
    document = build((HEADING, "#Limits"), (TEXT, sentences(40)))
    result = cut(document, ChunkSettings(size=100, overlap=30))
    first, second = result.cuts[0], result.cuts[1]
    repeated = second.text[: second.repeated_chars]
    assert repeated.startswith("Limits\n\nS")
    assert repeated.removeprefix("Limits\n\n").strip() in first.text
    assert estimate_tokens(repeated) <= 32
    assert second.tokens <= 110


def test_a_heading_never_ends_a_chunk() -> None:
    document = build(
        (TEXT, sentences(4)), (HEADING, "#Next"), (TEXT, sentences(12)), (TEXT, sentences(3))
    )
    result = cut(document, ChunkSettings(CutMethod.WINDOW, size=60, overlap=0))
    assert all(not text.endswith("Next") for text in own_texts(result))


# ---- Corner cases ---------------------------------------------------------------------


def test_a_table_that_fits_stays_whole() -> None:
    table = "Damage | Days\n" + "\n".join(f"Kind {n} | {n}" for n in range(10))
    document = build((HEADING, "#Limits"), (TEXT, sentences(8)), (TABLE, table))
    result = cut(document, ChunkSettings(size=100, overlap=10))
    assert sum(table in piece.text for piece in result.cuts) == 1
    assert result.cuts[-1].kind is ChunkKind.TABLE


def test_a_table_that_is_too_large_is_cut_between_rows_with_its_header() -> None:
    rows = [f"Kind {n} | {n} days" for n in range(60)]
    table = "Damage | Deadline\n" + "\n".join(rows)
    result = cut(build((HEADING, "#Deadlines"), (TABLE, table)), ChunkSettings(size=100, overlap=0))
    assert len(result.cuts) > 2
    for piece in result.cuts:
        assert piece.kind is ChunkKind.TABLE
        assert "Damage | Deadline\n" in piece.text
        assert piece.tokens <= 110
    found = [line for text in own_texts(result) for line in text.split("\n") if "Kind" in line]
    assert found == rows


def test_a_document_without_headings_falls_back_to_the_window_and_says_so() -> None:
    result = cut(build((TEXT, sentences(40))), ChunkSettings(size=100, overlap=0))
    assert result.fell_back_to_window
    assert len(result.cuts) > 3
    window = cut(build((TEXT, sentences(40))), ChunkSettings(CutMethod.WINDOW, size=100, overlap=0))
    assert window.cuts == result.cuts
    assert not window.fell_back_to_window


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("出張は事前に承認を受けてください。領収書は三十日以内に提出します。以上です。", 3),
        ("报销必须在三十天内提交。超过限额怎么办？请先联系经理！", 3),
        ("هل تم الدفع؟ نعم. شكرا لك.", 3),
        ("यह एक वाक्य है। यह दूसरा है।", 2),
        ("Dr. Beispiel paid 3.5 euros, e.g. for a tram. It was late.", 2),
        ("Am 3. Mai kommt Frau Dr. Beispiel. Sie bleibt z.B. bis Freitag.", 2),
        ("One line\nAnother line", 2),
        ("Really?! Yes... Fine.", 3),
        ("", 0),
    ],
)
def test_finds_sentences(text: str, count: int) -> None:
    ranges = split_sentences(text)
    assert len(ranges) == count
    assert "".join(text[start:end] for start, end in ranges) == text


def test_text_without_spaces_is_cut_at_a_sentence() -> None:
    text = "出張は事前に承認を受けてください。" * 30
    result = cut(build((TEXT, text)), ChunkSettings(size=100, overlap=0))
    assert len(result.cuts) > 3
    assert all(piece.text.endswith("。") for piece in result.cuts)
    assert "".join(own_texts(result)) == text


def test_overlap_as_large_as_the_chunk_is_refused() -> None:
    with pytest.raises(ChunkSettingsError, match="as large as the chunk") as error:
        ChunkSettings(size=200, overlap=200)
    assert "100" in error.value.next_step
    for size, overlap in ((200, 101), (200, -1), (10, 0), (100_000, 0)):
        with pytest.raises(ChunkSettingsError):
            ChunkSettings(size=size, overlap=overlap)


def test_a_small_rest_joins_its_neighbour() -> None:
    settings = ChunkSettings(size=100, overlap=0)
    result = cut(build((TEXT, sentences(10) + " The end.")), settings)
    assert all(piece.tokens >= settings.smallest_size for piece in result.cuts)
    assert result.cuts[-1].text.endswith("The end.")


def test_small_sections_join() -> None:
    document = build(
        (HEADING, "#Rules"),
        (HEADING, "##One"),
        (TEXT, "Short."),
        (HEADING, "##Two"),
        (TEXT, sentences(8)),
    )
    [only] = cut(document, ChunkSettings(size=200, overlap=0)).cuts
    assert only.heading_path == ("Rules",)
    assert only.repeated_chars == 0


def test_repeated_page_headers_are_left_out_and_named() -> None:
    document = build(
        (REPEATED, "Example Ltd, page 1"),
        (HEADING, "#Rules"),
        (TEXT, "The first half of the rule"),
        (REPEATED, "Example Ltd, page 2"),
        (TEXT, "and the second half."),
    )
    result = cut(document, ChunkSettings())
    [only] = result.cuts
    assert only.text == "Rules\n\nThe first half of the rule\n\nand the second half."
    assert len(only.ranges) == 2
    assert [document.text[a:b] for a, b in result.left_out] == [
        "Example Ltd, page 1",
        "Example Ltd, page 2",
    ]


def test_text_that_no_block_covers_is_kept() -> None:
    document = CutDocument("Lost words. Found words.", (Block(TEXT, 12, 24),))
    [only] = cut(document, ChunkSettings()).cuts
    assert only.text == "Lost words. Found words."


def test_an_empty_document_has_no_chunks() -> None:
    assert cut(CutDocument("", ()), ChunkSettings()).cuts == ()
    assert cut(CutDocument("  \n ", ()), ChunkSettings()).cuts == ()


def test_settings_have_a_version() -> None:
    assert ChunkSettings().version == ChunkSettings(size=800, overlap=80).version
    assert ChunkSettings().version != ChunkSettings(size=801).version
    assert ChunkSettings(smallest=80).version == ChunkSettings().version


# ---- Property test: join the chunks and compare them with the source text ------------------

_PLAIN = st.text(
    st.sampled_from("ab cd. e!\nf?。はい一二 ثم؟ 12,;-😀\u0301"), min_size=1, max_size=300
)
_LONG = st.integers(1, 60).map(lambda n: sentences(n))
_WORD = st.integers(1, 900).map(lambda n: "x" * n)
_CONTENT = st.one_of(_PLAIN, _LONG, _WORD)


@st.composite
def documents(draw: st.DrawFn) -> CutDocument:
    parts = []
    for _ in range(draw(st.integers(0, 8))):
        kind = draw(st.sampled_from(list(BlockKind)))
        content = draw(_CONTENT)
        if kind is HEADING:
            content = "#" * draw(st.integers(1, 3)) + " ".join(content.split())[:80]
        if kind is TABLE:
            content = "\n".join(f"a{n} | {content[:n]}" for n in range(draw(st.integers(1, 40))))
        parts.append((kind, content))
    document = build(*parts, header_lines=draw(st.integers(0, 2)))
    # Some ranges stand for redacted values and may not be cut.
    text, whole, position = document.text, [], 0
    for gap, length in draw(
        st.lists(st.tuples(st.integers(1, 200), st.integers(2, 20)), max_size=6)
    ):
        start = position + gap
        value = text[start : start + length]
        if start + length >= len(text) or "\n" in value:
            break
        if value != value.strip():
            continue  # a label neither starts nor ends with a space
        whole.append((start, start + length))
        position = start + length
    return CutDocument(text, document.blocks, tuple(whole))


@settings(max_examples=200, deadline=None)
@given(
    documents(),
    st.sampled_from(list(CutMethod)),
    st.sampled_from([50, 80, 200]),
    st.sampled_from([0, 10, 25]),
)
def test_no_text_is_lost(document: CutDocument, method: CutMethod, size: int, overlap: int) -> None:
    chosen = ChunkSettings(method, size=size, overlap=overlap)
    result = cut(document, chosen)
    assert result == cut(document, chosen)

    # Each character that is no space stands in exactly one chunk or in a left-out header.
    ranges = [r for piece in result.cuts for r in piece.ranges] + list(result.left_out)
    seen = [place for start, end in ranges for place in range(start, end)]
    assert len(seen) == len(set(seen))
    expected = {place for place, char in enumerate(document.text) if not char.isspace()}
    assert expected <= set(seen)

    # The chunks stand in the order of the text, and hold exactly what their ranges say.
    own = [r for piece in result.cuts for r in piece.ranges]
    assert own == sorted(own)
    for piece in result.cuts:
        joined = "\n\n".join(document.text[start:end] for start, end in piece.ranges)
        assert piece.text[piece.repeated_chars :] == joined
        assert joined.strip()
        for start, end in document.whole:
            assert not any(start < edge < end for r in piece.ranges for edge in r)
    longest = max((estimate_tokens(document.text[a:b]) for a, b in document.whole), default=0)
    assert all(piece.tokens <= size + chosen.smallest_size + longest for piece in result.cuts)


def test_a_sentence_without_an_end_leaves_room_for_heading_and_overlap() -> None:
    heading, body = "Limits", " ".join(f"word{letter}" for letter in "abcdefghij" * 40)
    text = f"{heading}\n\n{body}"
    blocks = (
        Block(BlockKind.HEADING, 0, len(heading)),
        Block(BlockKind.TEXT, len(heading) + 2, len(text), (heading,)),
    )
    first, *others = cut(CutDocument(text, blocks), ChunkSettings(size=100, overlap=20)).cuts
    assert first.text.startswith("Limits\n\nworda wordb")
    assert others
    for chunk in others:
        assert chunk.tokens <= 110
        assert chunk.text.startswith("Limits\n\nword")
        assert chunk.repeated_chars > len("Limits\n\n")
