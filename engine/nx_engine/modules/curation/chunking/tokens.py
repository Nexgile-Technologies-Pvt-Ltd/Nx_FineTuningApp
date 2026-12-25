"""Counts tokens without a tokenizer.

At this stage the base model is not chosen yet, and its tokenizer may not be on the
computer. So the size of a chunk is an estimate. The exact count with the tokenizer of
the chosen model belongs to the dataset (VIS-5).
"""

from __future__ import annotations

import re
from collections.abc import Callable

type TokenCounter = Callable[[str], int]

#: Named in the settings of a chunk set. A new way of counting gets a new name.
ESTIMATE = "estimate-1"

# Scripts without spaces between words: about one token for each character.
_DENSE = (
    "\u0e00-\u0e7f\u1100-\u11ff\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff"
)
_PIECE = re.compile(rf"([{_DENSE}])|([^\W\d_{_DENSE}]+)|(\d+)|([^\w\s]|_)")


def estimate_tokens(text: str) -> int:
    """Estimate the tokens of a text. Adding two texts never gives more than their sum."""
    total = 0
    for dense, word, number, _sign in _PIECE.findall(text):
        if dense:
            total += 1
        elif word:
            # Latin letters come in longer pieces than Arabic, Greek, Cyrillic or Hindi.
            total += 1 + (len(word) - 1) // (6 if word.isascii() else 4)
        elif number:
            total += (len(number) + 2) // 3
        else:
            total += 1
    return total
