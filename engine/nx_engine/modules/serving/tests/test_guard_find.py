"""Finding words and patterns, also in a text that comes in pieces. SRV-7, #144."""

from __future__ import annotations

import random
import time

import pytest
from nx_engine.modules.serving.guard.check import Scanner
from nx_engine.modules.serving.guard.patterns import MOST_HELD, Pattern, PatternError, fold
from nx_engine.modules.serving.guard.ready import ReadyFinder, pattern
from nx_engine.modules.serving.guard.words import Words


def found(scanner: Scanner, text: str) -> list[str]:
    places, sure = scanner.scan(text, 0, True)
    assert sure == len(text)
    return [text[start:end] for start, end in places]


def in_pieces(scanner: Scanner, text: str, size: int = 1) -> tuple[list[str], int]:
    """What it finds when the text comes in pieces, and the most that it held back."""
    at, places, held = 0, [], 0
    for end in range(size, len(text) + size, size):
        so_far = text[:end]
        new, sure = scanner.scan(so_far, at, end >= len(text))
        assert at <= sure <= len(so_far)
        assert all(last <= sure for _, last in new), "found, but not held back"
        places += new
        held = max(held, len(so_far) - sure)
        at = sure
    return [text[start:end] for start, end in places], held


WORDS = Words(["bomb", "New York", "ass", "A$AP", "炸弹", "nitro*", "boom", "Straße", "бомба"])


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("A Bomb. Two bombs, a bombing.", ["Bomb"]),
        ("BÖMB, bo\u200bmb, ｂｏｍｂ, 𝐛𝐨𝐦𝐛", ["BÖMB", "bo\u200bmb", "ｂｏｍｂ", "𝐛𝐨𝐦𝐛"]),
        ("a b\u043emb with a Cyrillic letter", ["b\u043emb"]),
        ("b0mb and a$$", ["b0mb", "a$$"]),
        ("boooomb, boooom, bomm", ["boooomb", "boooom"]),
        ("a b.o.m.b, b o m b, b_o_m_b", ["b.o.m.b", "b o m b", "b_o_m_b"]),
        ("in New  York, in New-York, in New Jersey", ["New  York", "New-York"]),
        ("nitroglycerin and nitro", ["nitroglycerin", "nitro"]),
        ("die STRASSE", ["STRASSE"]),
        ("ASAP is not A$AP", ["A$AP"]),
        ("他有炸弹在这里", ["炸弹"]),
        ("Бомба, бомбардировка", ["Бомба"]),
        ("hi!bomb", ["bomb"]),
        # Harmless.
        ("The class will assess 455 cases as soon as possible.", []),
        ("I am a man. A, B, C.", []),
        ("He was as sad as I was.", []),
    ],
)
def test_words_and_their_odd_spelling(text: str, expected: list[str]) -> None:
    assert found(WORDS, text) == expected
    for size in (1, 2, 3, 7):
        assert in_pieces(WORDS, text, size)[0] == expected, size


def test_words_hold_back_only_what_could_still_become_one() -> None:
    text = "The insurance pays for damage by water when the pipe was old. " * 5
    hits, held = in_pieces(WORDS, text)
    assert hits == []
    assert held <= len("insurance")  # The word that is being written, and no more.


def test_a_long_row_of_letters_is_not_held_back() -> None:
    _, held = in_pieces(WORDS, "x" * 500, 5)
    assert held <= 105


def test_random_texts_give_the_same_in_pieces_and_as_a_whole() -> None:
    draw = random.Random(144)
    bits = [
        "bomb",
        "b",
        "o",
        "m",
        " ",
        " ",
        ".",
        "-",
        "new",
        "York",
        "0",
        "a",
        "$",
        "炸",
        "弹",
        "\u0301",
    ]
    for _ in range(1500):
        text = "".join(draw.choice(bits) for _ in range(draw.randint(1, 14)))
        whole = found(WORDS, text)
        for size in (1, 2, 5):
            assert in_pieces(WORDS, text, size)[0] == whole, repr(text)


PATTERNS = {
    r"ab+c": "abc",
    r"\bfoo\b": "fo -",
    r"(ab|cd){2,3}x": ["ab", "cd", "x", "a"],
    r"a.*?z": "abz\n",
    r"a.{0,3}z": "abz\n",
    r"[^x]y{2}": "xyz",
    r"(?i)hello\s+world": ["hel", "lo", "HELLO", " ", "wor", "ld", "World"],
    r"\d{3}-\d{4}": "0123456789--",
    r"(a(b(c|d)*)+e)+": "abcde",
    r"a( b)*": "ab ",
    r"(?:x|yy|zzz)+q": "xyzqq",
    r"\w+@\w+\.\w+": "ab@.",
    r"(?s)a.b": "ab\né",
}


@pytest.mark.parametrize("source", PATTERNS)
def test_a_pattern_finds_the_same_in_pieces_and_as_a_whole(source: str) -> None:
    draw, made = random.Random(source), Pattern(source)
    hits = 0
    for _ in range(600):
        text = "".join(draw.choice(PATTERNS[source]) for _ in range(draw.randint(1, 16)))
        whole = found(made, text)
        hits += len(whole)
        for size in (1, 3):
            assert in_pieces(made, text, size)[0] == whole, repr(text)
    assert hits > 5


def test_a_pattern_that_only_re2_can_read_keeps_the_end_back() -> None:
    made = Pattern(r"\p{Lu}{3}-\d{4}")
    text = "Die Nummer ÄÖÜ-1234 gilt. " * 20
    hits, held = in_pieces(made, text)
    assert hits == ["ÄÖÜ-1234"] * 20
    assert held <= MOST_HELD


def test_a_pattern_holds_nothing_back_in_an_ordinary_text() -> None:
    _, held = in_pieces(Pattern(r"KD-\d{6}"), "The customer pays the excess, then we pay the rest.")
    assert held == 0
    assert in_pieces(Pattern(r"KD-\d{6}"), "It is KD-123456.") == (["KD-123456"], 9)


def test_a_match_without_an_end_is_not_held_back_for_ever() -> None:
    text = "a" + " b" * 600
    _, held = in_pieces(Pattern(r"(?s)a.*z"), text, 3)
    assert held <= MOST_HELD + 3


def test_letters_of_another_width_and_invisible_ones() -> None:
    assert found(Pattern(r"KD-\d{4}"), "ＫＤ－１２\u200b３４ and KD-1\u00ad234") == [
        "ＫＤ－１２\u200b３４",
        "KD-1\u00ad234",
    ]
    assert fold("ﬁt") == ("fit", [0, 0, 1, 2])
    assert fold("fit") == ("fit", None)


@pytest.mark.parametrize(
    ("source", "says"),
    [
        ("(", "cannot be read"),
        ("(?=a)b", "cannot be read"),
        ("a*", "empty text"),
        ("^a", "do not work here"),
        (r"a\z", "do not work here"),
        ("x" * 501, "longer than 500"),
    ],
)
def test_a_pattern_that_cannot_be_used_says_why(source: str, says: str) -> None:
    with pytest.raises(PatternError, match=says):
        Pattern(source)


@pytest.mark.parametrize("source", ["[^a]b", r"\$5", "[$]5", r"\^2"])
def test_signs_that_only_look_like_an_anchor(source: str) -> None:
    Pattern(source)


def test_a_hostile_pattern_and_a_long_text_stay_quick() -> None:
    started = time.perf_counter()
    assert found(Pattern(r"(a+)+b"), "a" * 200_000) == []
    assert found(WORDS, "a " * 50_000 + "x") == []
    assert found(WORDS, "The quick brown fox jumps over the lazy dog. " * 4_000) == []
    assert time.perf_counter() - started < 5


@pytest.mark.parametrize(
    ("which", "text", "expected"),
    [
        (ReadyFinder.EMAIL, "Mail anna.sample@example.com.", ["anna.sample@example.com"]),
        (ReadyFinder.EMAIL, "3 @ 4 euros, a@b", []),
        (ReadyFinder.PHONE, "+49 30 901820, not 030 901820", ["+49 30 901820"]),
        (ReadyFinder.PHONE, "2 + 3 = 5", []),
        (ReadyFinder.CARD, "4111 1111 1111 1111", ["4111 1111 1111 1111"]),
        (ReadyFinder.CARD, "4111 1111 1111 1112, 0000 0000 0000 0000", []),
        (ReadyFinder.IBAN, "DE89 3704 0044 0532 0130 00 BIC COBA", ["DE89 3704 0044 0532 0130 00"]),
        (ReadyFinder.IBAN, "GB82WEST12345698765432", ["GB82WEST12345698765432"]),
        (ReadyFinder.IBAN, "DE88 3704 0044 0532 0130 00", []),
        (ReadyFinder.SECRET, "Use AKIAIOSFODNN7EXAMPLE here", ["AKIAIOSFODNN7EXAMPLE"]),
        (ReadyFinder.SECRET, "the task-force and a sk-ill", []),
    ],
)
def test_the_ready_patterns(which: ReadyFinder, text: str, expected: list[str]) -> None:
    """The card numbers, accounts and keys are the public examples of their makers."""
    assert found(pattern(which), text) == expected
    assert in_pieces(pattern(which), text)[0] == expected
