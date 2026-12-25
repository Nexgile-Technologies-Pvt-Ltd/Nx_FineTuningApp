"""Reads what a document says about itself: from when, where, and which version.

Only words that say it count. "Valid from 1 March 2026" is a date of effect. The date of a
letter, the year in a file name and the day on which a file was saved are not. When the text
says nothing, says it twice, or can be read in two ways, the result says so and a person
answers. Nothing here is a guess.

The words are known in English, German, French and Spanish. In another language only dates
after words of these four are found, so the app asks more often.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from . import regions

READER = 1
"""Goes up when this file finds something else, so that documents are read again."""

#: Characters from the start and from the end of a text that are read (proposed). The first
#: page says what applies to the document. A date in the middle is about one of its rules.
START, END = 2000, 1000


class DateProblem(StrEnum):
    """Why nobody knows from when a document applies."""

    MISSING = "missing"
    #: It names several dates of effect.
    SEVERAL = "several"
    #: "03/04/2026" is in March or in April, and "January 2026" names no day.
    UNCLEAR = "unclear"


@dataclass(frozen=True, slots=True)
class Facts:
    """What a document says about itself, with the words that say it."""

    effective_from: date | None
    #: Set when `effective_from` is empty.
    date_problem: DateProblem | None
    date_quotes: tuple[str, ...]
    #: Such as "2.1".
    version: str | None
    version_quote: str | None
    #: Codes of `regions`.
    regions: tuple[str, ...]
    region_quotes: tuple[str, ...]


def read(name: str, folder: str, title: str, text: str, language: str | None) -> Facts:
    """Everything has to be redacted already, because the quotes are stored and shown."""
    stem = _stem(name)
    start, end = text[:START], text[START:][-END:]
    found = [*_dates(stem, language), *_dates(start, language), *_dates(end, language)]
    days = {day for day, _ in found}
    day = next(iter(days)) if len(days) == 1 else None
    problem = None
    if not found:
        problem = DateProblem.MISSING
    elif len(days - {None}) > 1:
        problem = DateProblem.SEVERAL
    elif day is None:
        problem = DateProblem.UNCLEAR
    version, version_quote = _version(stem, title, start)
    where, region_quotes = _regions(stem, folder, title, start)
    return Facts(
        effective_from=day,
        date_problem=problem,
        date_quotes=_once(quote for _, quote in found),
        version=version,
        version_quote=version_quote,
        regions=where,
        region_quotes=region_quotes,
    )


def _once(quotes: Iterator[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(quotes))[:5]


def _plain(text: str) -> str:
    return " ".join(text.split())[:160]


def _stem(name: str) -> str:
    """The name without its ending, such as ".pdf"."""
    return re.sub(r"\.[A-Za-z][A-Za-z0-9]{1,4}$", "", name)


# ---- Dates ----------------------------------------------------------------------------------

_MONTHS = {
    word: number
    for number, words in enumerate(
        (
            "january jan januar jänner janvier janv enero ene",
            "february feb februar février févr febrero",
            "march mar märz mars marzo",
            "april apr avril avr abril abr",
            "may mai mayo",
            "june jun juni juin junio",
            "july jul juli juillet juil julio",
            "august aug août agosto ago",
            "september sept sep septembre septiembre",
            "october oct oktober okt octobre octubre",
            "november nov novembre noviembre",
            "december dec dezember dez décembre déc diciembre dic",
        ),
        start=1,
    )
    for word in words.split()
}
_MONTH = "(?:" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\b\.?"
#: One date in any way of writing. The groups say which one it was.
_DATE = rf"""(?:
    (?P<y1>\d{{4}})\s?[-/.年]\s?(?P<m1>\d{{1,2}})\s?[-/.月]\s?(?P<d1>\d{{1,2}})(?!\d)
  | (?P<d2>\d{{1,2}})\.\s?(?P<m2>\d{{1,2}})\.\s?(?P<y2>\d{{4}})(?!\d)
  | (?P<a3>\d{{1,2}})[/-](?P<b3>\d{{1,2}})[/-](?P<y3>\d{{4}})(?!\d)
  | (?P<d4>\d{{1,2}})(?:st|nd|rd|th|er|\.|º)?\s+(?:of\s+|de\s+)?(?P<m4>{_MONTH}),?
      \s+(?:de\s+|del\s+)?(?P<y4>\d{{4}})(?!\d)
  | (?P<m5>{_MONTH})\s+(?P<d5>\d{{1,2}})(?:st|nd|rd|th)?,?\s+(?P<y5>\d{{4}})(?!\d)
  | (?P<part>(?:{_MONTH}\s+(?:de\s+|del\s+)?)?(?:19|20)\d{{2}}(?!\d)
      | \d{{1,2}}[./-]\d{{1,2}}[./-]\d{{2}}(?!\d))
)"""
#: The words that say from when something applies.
_CUES = r"""(?:
    (?<!cost\s)(?<!cost-)effective(?:\s+(?:date|as\s+of|from|on|since|starting))*
  | valid\s+(?:from|as\s+of|since) | valid-from
  | in\s+(?:force|effect)\s+(?:from|since|as\s+of|on)
  | (?:comes?|came|enters?|entered|goes|went)\s+into\s+(?:force|effect)(?:\s+(?:on|from|as\s+of))?
  | takes?\s+effect(?:\s+(?:on|from|as\s+of))?
  | appli(?:es|cable)\s+(?:from|as\s+of|since)
  | gültig\s+(?:ab|seit|vom|von) | gültigkeit\s+ab | gilt\s+(?:ab|seit) | gültig-ab
  | (?:tritt|treten|trat|traten)\s+(?:am|zum|mit\s+wirkung\s+(?:vom|zum))
  | in\s+kraft\s+(?:ab|seit|getreten\s+am) | inkrafttreten | datum\s+des\s+inkrafttretens
  | wirksam\s+(?:ab|zum|seit)
  | en\s+vigueur\s+(?:à\s+(?:compter|partir)\s+du?|depuis|le|au)
  | (?:entre|entrera|est\s+entrée?)\s+en\s+vigueur\s+(?:le|au|à\s+(?:compter|partir)\s+du?)
  | (?:applicable|valable)\s+(?:à\s+(?:compter|partir)\s+du?|depuis)
  | prend\s+effet(?:\s+(?:le|au|à\s+(?:compter|partir)\s+du?))? | date\s+d['’]effet
  | date\s+d['’]entrée\s+en\s+vigueur
  | en\s+vigor\s+(?:desde|a\s+partir\s+del?)
  | (?:entra|entrará|entró)\s+en\s+vigor(?:\s+(?:el|a\s+partir\s+del?))?
  | (?:vigente|válid[oa]|aplicable)\s+(?:desde|a\s+partir\s+del?)
  | fecha\s+de\s+(?:vigencia|efecto|entrada\s+en\s+vigor)
)"""
_FROM = re.compile(
    rf"\b{_CUES}[\s:|*_\-–—]*(?:(?:on|from|the|den|dem|am|le|du|el)\s+)?{_DATE}", re.I | re.X
)
_ANY_DATE = re.compile(rf"(?<![\d.]){_DATE}", re.I | re.X)
_DAY_FIRST = {"de", "fr", "es"}


def _dates(text: str, language: str | None) -> Iterator[tuple[date | None, str]]:
    """Each date of effect with its words. An empty date is one that nobody can tell."""
    for match in _FROM.finditer(text.replace("_", " ")):
        yield _day(match, language), _plain(match[0])


def _day(match: re.Match[str], language: str | None) -> date | None:
    parts = match.groupdict()
    if parts["part"]:
        return None
    if parts["y3"]:
        one, two = int(parts["a3"]), int(parts["b3"])
        if one > 12 or one == two or language in _DAY_FIRST:
            return _made(parts["y3"], two, one)
        return _made(parts["y3"], one, two) if two > 12 else None
    kind = next(kind for kind in "1245" if parts[f"y{kind}"])
    month = parts[f"m{kind}"]
    number = int(month) if month.isdigit() else _MONTHS[month.casefold().rstrip(".")]
    return _made(parts[f"y{kind}"], number, int(parts[f"d{kind}"]))


def _made(year: str, month: int, day: int) -> date | None:
    try:
        return date(int(year), month, day)
    except ValueError:
        return None


# ---- Version --------------------------------------------------------------------------------

_NUMBER = r"(\d{1,4}(?:\.\d{1,3}){0,2})"
_VERSION_IN_NAME = re.compile(
    r"(?<![^\W_])(?:v|ver|vers|version|versión|rev|revision|révision|revisión|fassung|ausgabe"
    rf"|edition|édition|edición)[\s_.\-]*{_NUMBER}(?![^\W_])",
    re.I,
)
_VERSION_IN_TEXT = re.compile(
    r"\b(?:version|versión|revision|révision|revisión|rev\.|fassung|ausgabe)"
    rf"\s*(?:no\.?|nr\.?|n[°º])?\s*[:|]?\s*{_NUMBER}(?![\w])",
    re.I,
)


def _version(stem: str, title: str, start: str) -> tuple[str | None, str | None]:
    """The name counts first. A text that names several, such as a history, says nothing."""
    for found in (
        list(_VERSION_IN_NAME.finditer(stem)),
        list(_VERSION_IN_TEXT.finditer(title)),
        list(_VERSION_IN_TEXT.finditer(start)),
    ):
        if len({order_of(match[1]) for match in found}) == 1:
            return found[0][1], _plain(found[0][0])
        if found:
            return None, None
    return None, None


def order_of(version: str) -> tuple[int, ...]:
    """To compare versions: 2.10 is later than 2.9, and 2 is the same as 2.0."""
    numbers = [int(part) for part in re.findall(r"\d+", version)]
    while len(numbers) > 1 and numbers[-1] == 0:
        numbers.pop()
    return tuple(numbers)


# ---- Area -----------------------------------------------------------------------------------

#: "Region: Germany" and "applies to all employees in Germany".
_WHERE = re.compile(
    r"\b(?:(scope|jurisdiction|region|country|countries|territory|geltungsbereich|land|länder"
    r"|champ\s+d['’]application|pays|ámbito(?:\s+de\s+aplicación)?|país(?:es)?|región|région)\s*[:|]"
    r"|(appli(?:es|cable)\s+(?:to|in)|valid\s+in|gilt\s+(?:für|in)|gültig\s+(?:für|in)"
    r"|s['’]applique(?:\s+(?:à|aux?|en))?|se\s+aplica(?:\s+(?:a|en))?)\b)([^\n]{0,160})",
    re.I,
)
#: What stands before the first area of a sentence. "Applies to trips to France" is about trips.
_BEFORE = re.compile(
    r"(?:^|\b(?:in|within|across|for|für|en|au|aux|dans|pour|para))[\s:|*]*(?:the\s+|der\s+|den\s+)?$",
    re.I,
)
#: "Everywhere except in Germany" needs a person.
_EXCEPT = re.compile(
    r"\b(?:except|excluding|other\s+than|not|außer|ausgenommen|nicht|sauf|excepté|hors|pas"
    r"|excepto|salvo|no)\b",
    re.I,
)


def _regions(
    stem: str, folder: str, title: str, start: str
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """A sentence about the area counts first, then the name, the title and the folder.

    A quote holds the first words and the areas. The rest of the sentence can be anything.
    """
    said: dict[str, str] = {}
    for match in _WHERE.finditer(start):
        sentence = re.split(r"(?<=[^\W\d_]{2})\.\s", match[3], maxsplit=1)[0]
        found = list(regions.find(sentence))
        if not found or not _BEFORE.search(sentence[: found[0][1].start()]):
            continue
        if _EXCEPT.search(sentence):
            return (), ()
        quote = f"{_plain(match[1] or match[2])}: {', '.join(place[0] for _, place in found)}"
        for code, _ in found:
            said.setdefault(code, quote)
    if said:
        return tuple(said), _once(iter(said.values()))
    for text, is_name in ((stem, True), (title, False), (folder, True)):
        named = {code: place[0] for code, place in regions.find(text, is_name=is_name)}
        if named:
            return tuple(named), _once(iter(named.values()))
    return (), ()


# ---- Which documents belong together --------------------------------------------------------

#: Words of a name that say which version it is, and not what it is about. "Draft" is not one
#: of them: a draft replaces nothing.
_STATE_WORDS = re.compile(
    r"(?<![^\W_])(?:final|new|neu|neue|neuer|old|alt|alte|alter|current|aktuell|signed|signiert"
    r"|nouveau|nouvelle|ancien|ancienne|nuevo|nueva|antiguo|antigua|vigente)(?![^\W_])",
    re.I,
)
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
_CUE_WORDS = re.compile(rf"(?<![^\W_]){_CUES}(?![^\W_])", re.I | re.X)


def key_of(name: str, folder: str = "") -> str:
    """What a name is about: without version, date, area and state. Empty when nothing is left.

    One word such as "Policy" says little, so documents with such a name belong together only
    when their folders say the same.
    """
    words = _words(_stem(name))
    if len(words) >= 2 or not words:
        return " ".join(words)
    return " ".join([*(word for part in folder.split("/") for word in _words(part)), "/", *words])


def title_key_of(title: str) -> str:
    """The same for a title in the text. One word such as "Contents" says nothing."""
    words = _words(title)
    return " ".join(words) if len(words) >= 2 else ""


def _words(text: str) -> list[str]:
    text = unicodedata.normalize("NFKC", text).replace("_", " ")
    for pattern in (_VERSION_IN_NAME, _CUE_WORDS, _ANY_DATE, _YEAR, _STATE_WORDS):
        text = pattern.sub(" ", text)
    return re.findall(r"[^\W_]+", regions.without_regions(text).casefold())


def digest_of(project_id: str, key: str) -> str | None:
    """Stored in place of the key, because a name can hold personal data."""
    if not key:
        return None
    return hashlib.sha256(f"{project_id}\x1f{key}".encode()).hexdigest()[:32]


def names_differ(one: str, two: str) -> bool:
    """Whether two names say that they are two versions, by a number or a date."""

    def said(name: str) -> tuple[object, ...]:
        stem = _stem(name).replace("_", " ")
        versions = {order_of(match[1]) for match in _VERSION_IN_NAME.finditer(stem)}
        dates = {_plain(match[0]) for match in _ANY_DATE.finditer(stem)}
        return versions, dates

    return said(one) != said(two)


def year_of(name: str) -> str | None:
    """The year in a name such as "Price list 2026", which has no whole date."""
    stem = _stem(name).replace("_", " ")
    whole = [match for match in _ANY_DATE.finditer(stem) if match["part"] is None]
    years = set(_YEAR.findall(stem))
    return years.pop() if len(years) == 1 and not whole else None


def title_of(headings: Sequence[str]) -> str:
    """The first heading of a document that has words."""
    return next((_plain(text) for text in headings if re.search(r"[^\W\d_]", text)), "")
