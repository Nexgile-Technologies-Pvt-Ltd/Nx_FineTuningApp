"""Made-up documents and pairs. The same number always gives the same text, so nothing has to be kept.

Everything is generated from a few word lists. No sentence comes from a real document.
"""

from __future__ import annotations

import json
import random
from collections.abc import Iterator

SUBJECTS = [
    "The claim",
    "The invoice",
    "The delivery",
    "This contract",
    "The customer",
    "A supplier",
    "The machine",
    "The audit",
]
VERBS = [
    "was checked",
    "has to be renewed",
    "is described",
    "was returned",
    "must be approved",
    "was delayed",
    "is covered",
]
PLACES = [
    "in the first quarter",
    "by the second team",
    "after the inspection",
    "under the new terms",
    "at the main site",
]
REASONS = [
    "because a date was missing",
    "as agreed in writing",
    "although the limit was reached",
    "before the end of the month",
]
FOLDERS = (
    "claims",
    "contracts",
    "invoices",
    "manuals",
    "minutes",
    "policies",
    "reports",
    "tickets",
)


def sentence(draw: random.Random) -> str:
    """One sentence of about 14 words, with a number that makes it different from the others."""
    parts = (draw.choice(SUBJECTS), f"{draw.randrange(10**6):06d}", draw.choice(VERBS))
    return f"{' '.join(parts)} {draw.choice(PLACES)} {draw.choice(REASONS)}."


def document(number: int, words: int = 400) -> tuple[str, bytes]:
    """The path and the text of one document."""
    draw = random.Random(number)
    lines = [f"Sample {number}: made up for a measurement", ""]
    lines += (sentence(draw) for _ in range(words // 14))
    folder = FOLDERS[number % len(FOLDERS)]
    return f"{folder}/{number // 1000:03d}/sample-{number:06d}.txt", "\n".join(lines).encode()


def pairs(count: int, *, first: int = 0) -> Iterator[bytes]:
    """Lines of a JSON Lines file, each with a question and an answer."""
    for number in range(first, first + count):
        draw = random.Random(f"pair {number}")
        question = f"Sample question {number}: what happened to case {draw.randrange(10**9):09d}? {sentence(draw)}"
        answer = f"{sentence(draw)} {sentence(draw)}"
        row = {"question": question, "answer": answer}
        yield json.dumps(row).encode() + b"\n"
