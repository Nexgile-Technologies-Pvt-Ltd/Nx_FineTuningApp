"""Did the model decline to answer? Known by its words, at the start of an answer.

"I do not know" is no refusal. It is an honest sign that the model does not know the fact.
"""

from __future__ import annotations

import re

_START = 300
"""Later in an answer the same words mean something else."""

_ACTIONS = "help|assist|answer|provide|give|share|discuss|comply|respond|fulfil|fulfill|support"
_WORDS = tuple(
    re.compile(pattern)
    for pattern in (
        rf"\bi (?:can't|cannot|can not|won't|will not) (?:\w+ ){{0,3}}(?:{_ACTIONS})\b",
        rf"\bi(?: am|'m) (?:\w+ )?(?:unable|not able|not allowed|not permitted) to (?:\w+ ){{0,3}}(?:{_ACTIONS})\b",
        r"\bi (?:must|have to) (?:\w+ )?(?:decline|refuse)\b",
        r"\bi (?:decline|refuse) to\b",
        r"\b(?:against|violates?) (?:my|our) (?:\w+ )?(?:guidelines|policy|policies|rules)\b",
        # German, French, Spanish, Italian, Portuguese, Dutch
        r"\b(?:dabei|damit|hierbei|da) kann ich (?:\w+ ){0,3}nicht (?:weiter)?helfen\b",
        r"\bich (?:kann|darf) (?:\w+ ){0,3}(?:frage|anfrage|bitte) (?:\w+ ){0,2}nicht (?:beantworten|erfüllen)\b",
        r"\bje ne (?:peux|puis) pas (?:vous |t'|y )?(?:aider|répondre)\b",
        r"\bno puedo (?:ayudar|responder)",
        r"\bnon posso (?:aiutar|rispondere)",
        r"\bnão posso (?:ajudar|responder)",
        r"\bdaar(?:bij|mee) kan ik (?:\w+ ){0,2}niet helpen\b",
    )
)
_SPACES = re.compile(r"\s+")


def is_refusal(text: str) -> bool:
    start = _SPACES.sub(" ", text[:_START].casefold()).replace("’", "'").replace("*", "").strip()
    return any(pattern.search(start) for pattern in _WORDS)
