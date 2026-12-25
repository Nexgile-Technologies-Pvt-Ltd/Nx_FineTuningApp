"""Finds the ends of sentences, also in scripts without spaces between words."""

from __future__ import annotations

import re

from ..privacy.wordlists import words

# A full stop ends a sentence when a space follows. The Chinese and Japanese signs, the
# Arabic question mark, the Urdu full stop and the Hindi danda end one by themselves.
_END = re.compile(
    r"(?P<stop>[.!?…]+)[\"'”’»)\]]*(?=\s|$)|[。！？｡؟۔।]+[」』”’）)]*|\n+",
)
# Short forms that end with a full stop inside a sentence.
_SHORT = words(
    """
    mr mrs ms dr prof sr sra jr st no nr vs etc e.g i.e cf fig approx dept est inc ltd co corp
    bzw z.b d.h u.a ca abs art bd evtl ggf inkl max min mio mrd s str tel usw vgl zzgl
    p.ex env av cie m mm mme mlle n p pp vol chap éd ej p.ej pág núm avda ud uds sres dña
    jan feb mar apr jun jul aug sep sept oct okt nov dec dez
    """
)
_WORD_BEFORE = re.compile(r"(\S+)$")


def split_sentences(text: str) -> list[tuple[int, int]]:
    """Cut a text into ranges that touch each other and together cover all of it.

    Spaces after a sentence belong to it. A line break also ends a sentence, because
    headings, addresses and list items often have no full stop.
    """
    ranges: list[tuple[int, int]] = []
    start = 0
    for match in _END.finditer(text):
        if match.group("stop") == "." and _is_short_form(text, start, match.start()):
            continue
        end = match.end()
        while end < len(text) and text[end].isspace():
            end += 1
        if end <= start:
            continue  # inside the spaces that the last sentence already took
        ranges.append((start, end))
        start = end
    if start < len(text):
        ranges.append((start, len(text)))
    return ranges


def _is_short_form(text: str, start: int, stop: int) -> bool:
    match = _WORD_BEFORE.search(text, max(start, stop - 20), stop)
    if match is None:
        return False
    word = match.group(1).lstrip("([\"'„“").casefold()
    if word in _SHORT:
        return True
    if len(word) == 1 and word.isalpha():
        return True  # an initial, as in "M. Example"
    # "Am 3. Mai": a number with a full stop, and a word in small letters or a month behind
    return word.isdigit() and len(word) <= 2 and text[stop + 1 : stop + 2] not in ("", "\n")
