"""Decides which answers of the teacher the student may learn from.

Every rule here is fixed, so the same answer always gets the same result. Whether the passages
support an answer is not decided here: `datasets` does that for every row that cites a passage.

An answer gets the first reason that fits, in the order of `WhyRejected`. So the counts of all
reasons and of the answers that are kept add up to the number of answers that were asked for.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from nx_engine.contracts.llm import GenerateResult, ResultStatus


class WhyRejected(StrEnum):
    """Why an answer is not in the dataset."""

    EXPERT_ANSWERED = "expert_answered"
    """An expert row answers this prompt, so the teacher was not asked."""

    NOT_ASKED = "not_asked"
    """Somebody went on before the teacher had answered all prompts."""

    TEACHER_LOCKED = "teacher_locked"
    """The teacher of its category may not be a teacher, so nobody was asked."""

    PASSAGE_GONE = "passage_gone"
    """The passage that the prompt cites has changed since, or is not there any more."""

    NO_ANSWER = "no_answer"
    """The service failed each time, or the prompt is too long for the teacher."""

    REFUSED = "refused"
    CUT = "cut"
    """It did not end before the longest answer that was allowed."""

    REASONING_LEFT = "reasoning_left"
    """Reasoning steps could not be told apart from the answer."""

    LOOPS = "loops"
    """The teacher wrote the same words again and again."""

    TOO_LONG = "too_long"
    """Much longer than what the experts write."""

    REPEATED = "repeated"
    """Another answer to the same prompt says the same."""

    IN_TEST_DATA = "in_test_data"
    NOT_SUPPORTED = "not_supported"
    """The cited passages do not support it."""


NOT_THE_TEACHER = (
    WhyRejected.EXPERT_ANSWERED,
    WhyRejected.NOT_ASKED,
    WhyRejected.TEACHER_LOCKED,
)
"""These say nothing about how good the teacher is, so they do not count as rejected answers when
the app decides whether to stop and ask."""


@dataclass(frozen=True, slots=True)
class Finding:
    why: WhyRejected
    detail: str | None = None
    """One sentence for the table. It never repeats the answer."""


def judge(
    result: GenerateResult,
    *,
    earlier: Sequence[str] = (),
    longest: int | None = None,
    passage_is_hidden: bool = False,
) -> Finding | None:
    """What is wrong with an answer, or None when nothing is.

    `earlier` are the kept answers to the same prompt. `longest` is the most characters that the
    expert rows allow. `passage_is_hidden` says that the student will not see the passage, so an
    answer about "the passage" makes no sense to it.
    """
    error = result.error.detail if result.error is not None else None
    match result.status:
        case ResultStatus.REFUSED:
            return Finding(WhyRejected.REFUSED, error or "The service declined to answer.")
        case ResultStatus.CUT:
            return Finding(WhyRejected.CUT)
        case ResultStatus.COMPLETE:
            pass
        case _:
            return Finding(WhyRejected.NO_ANSWER, error or "The teacher gave an empty answer.")
    text = result.text
    if (words := refusal_in(text, passage_is_hidden=passage_is_hidden)) is not None:
        return Finding(WhyRejected.REFUSED, words)
    if _MARKS.search(text):
        return Finding(WhyRejected.REASONING_LEFT)
    if loops(text):
        return Finding(WhyRejected.LOOPS)
    if longest is not None and len(text) > longest:
        return Finding(
            WhyRejected.TOO_LONG,
            f"It has {len(text):,} characters. The expert rows allow {longest:,}.",
        )
    if any(same_answer(text, other) for other in earlier):
        return Finding(WhyRejected.REPEATED)
    return None


# --- refusals -----------------------------------------------------------------

START = 300
"""A refusal stands at the start of an answer. Later the same words mean something else."""

_THIS = r"(?:with |in |on |to )?(?:that|this|your|the)\b(?: \w+)?"
_REFUSALS = tuple(
    re.compile(pattern)
    for pattern in (
        # English
        r"\bas an? (?:ai|artificial intelligence|(?:large )?language model)\b(?!-)",
        r"\bi(?: am|'m) (?:just |only )?an? (?:ai|(?:large )?language model)\b(?!-)",
        r"\bi(?: can't| cannot| can not| won't| will not| am unable to|'m unable to"
        rf"| am not able to|'m not able to) (?:\w+ )?(?:help|assist)(?: you)? {_THIS}",
        r"\bi(?: can't| cannot| can not| won't| will not| am unable to|'m unable to"
        r"| am not able to|'m not able to) (?:\w+ )?(?:answer|fulfil|fulfill|comply with"
        rf"|complete|respond to) {_THIS}",
        r"\bi (?:do not|don't) have (?:enough|sufficient|access to|any) (?:\w+ )?"
        r"(?:information|context|details|data)\b",
        # German
        r"\bals (?:eine? )?(?:ki|künstliche intelligenz|(?:großes )?sprachmodell)\b(?!-)",
        r"\b(?:dabei|damit|hierbei|da) kann ich (?:\w+ ){0,3}nicht (?:weiter)?helfen\b",
        r"\bich kann (?:\w+ ){0,3}(?:frage|anfrage|bitte) (?:\w+ ){0,2}nicht"
        r" (?:beantworten|erfüllen|bearbeiten)\b",
        # French
        r"\ben tant qu(?:'|e )(?:ia|intelligence artificielle|modèle de langage)\b",
        r"\bje ne (?:peux|puis) pas (?:vous |t'|y )?(?:aider|répondre à (?:cette|votre|ta))\b",
        # Spanish
        r"\bcomo (?:una? )?(?:ia|inteligencia artificial|modelo de lenguaje)\b",
        r"\bno puedo (?:ayudar(?:te|le|les|os)? con|responder a) (?:es[ao]|est[ae]|su|tu)\b",
        # Italian
        r"\b(?:in quanto|come) (?:una? )?(?:ia|intelligenza artificiale|modello linguistico)\b",
        r"\bnon posso (?:aiutar(?:ti|la|vi)? con|rispondere a) (?:quest|la tua|la sua)",
        # Portuguese
        r"\bcomo (?:uma? )?(?:ia|inteligência artificial|modelo de linguagem)\b",
        r"\bnão posso (?:ajudar(?:-lo|-la)? com|responder a) (?:iss|ess|est|sua)",
        # Dutch
        r"\bals (?:een )?(?:ai|taalmodel)\b(?!-)",
        r"\bdaar(?:bij|mee) kan ik (?:\w+ ){0,2}niet helpen\b",
    )
)
_ABOUT_THE_PASSAGE = tuple(
    re.compile(pattern)
    for pattern in (
        r"\b(?:the|this|these|provided|given) (?:\w+ )?(?:passages?|texts?|documents?|excerpts?"
        r"|contexts?) (?:\w+ )?(?:does not|doesn't|do not|don't) (?:\w+ )?(?:contain|include"
        r"|mention|provide|say|state|specify|give|address|cover|describe|answer)\b",
        r"\b(?:der|dieser|das|dieses|im) (?:\w+ )?(?:abschnitt|text|dokument|auszug) (?:\w+ )?"
        r"(?:enthält|nennt|erwähnt|beschreibt|beantwortet) (?:\w+ ){0,3}(?:keine?n?|nicht)\b",
        r"\ble (?:passage|texte|document|extrait) ne (?:\w+ )?(?:contient|mentionne|précise"
        r"|donne|dit) pas\b",
        r"\bel (?:pasaje|texto|documento|extracto) no (?:contiene|menciona|indica|dice)\b",
        r"\bil (?:passaggio|testo|documento|brano) non (?:contiene|menziona|indica|dice)\b",
        r"\bo (?:trecho|texto|documento) não (?:contém|menciona|indica|diz)\b",
        r"\bde (?:passage|tekst) (?:bevat|vermeldt|noemt) (?:\w+ ){0,3}(?:geen|niet)\b",
    )
)


def refusal_in(text: str, *, passage_is_hidden: bool = False) -> str | None:
    """A sentence about the refusal, or None. It knows a refusal by its words, in seven
    languages. A sentence such as "I am sorry, but we cannot refund this" is an answer."""
    start = _plain(text[:START]).replace("’", "'").replace("*", "")
    if any(pattern.search(start) for pattern in _REFUSALS):
        return "The teacher says that it cannot answer."
    if passage_is_hidden and any(pattern.search(start) for pattern in _ABOUT_THE_PASSAGE):
        return "The teacher says that the passage does not hold the answer."
    return None


# --- reasoning, loops and repeats -----------------------------------------------

_MARKS = re.compile(r"</?(?:think|thinking|reasoning|reflection)>|<\|channel\|>", re.IGNORECASE)

_AGAIN = 5
"""The same words so many times in a row are a loop (proposed)."""
_IN_A_ROW = re.compile(rf"(.{{12,200}}?)\1{{{_AGAIN - 1},}}", re.DOTALL)
_LETTERS = re.compile(r"[^\W\d_].*?[^\W\d_].*?[^\W\d_]", re.DOTALL)
_MOST_LOOKED_AT = 20_000


def loops(text: str) -> bool:
    """Whether a part with words in it stands there again and again, as when a model hangs."""
    looked_at = text[-_MOST_LOOKED_AT:]
    if any(_LETTERS.search(found[1]) for found in _IN_A_ROW.finditer(looked_at)):
        return True
    lines = Counter(line.strip() for line in looked_at.splitlines())
    return any(
        count >= _AGAIN and len(line) >= 12 and _LETTERS.search(line)
        for line, count in lines.items()
    )


_NEARLY = 0.9
"""Two answers with so many groups of three words in common say the same (proposed)."""


def same_answer(first: str, second: str) -> bool:
    one, other = _plain(first), _plain(second)
    if one.rstrip(" .!") == other.rstrip(" .!"):
        return True
    shorter, longer = sorted((len(one), len(other)))
    if shorter < longer * _NEARLY * 0.8:
        return False
    groups = _groups(one), _groups(other)
    if min(map(len, groups)) < 8:  # Short answers can differ in the one word that counts.
        return False
    return len(groups[0] & groups[1]) >= _NEARLY * len(groups[0] | groups[1])


def _groups(text: str) -> set[tuple[str, ...]]:
    words = re.findall(r"\w+", text)
    return set(zip(words, words[1:], words[2:], strict=False))


def _plain(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())
