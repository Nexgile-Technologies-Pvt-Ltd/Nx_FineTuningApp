"""Names of people, found by titles, labels, word lists and repetition.

There is no language model behind this, because no text may reach a model before it is
redacted (CUR-5). Rules miss names that stand alone without a title, a label or a
known given name. The sample check shows how many, and customers can add word lists.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from functools import lru_cache
from itertools import pairwise

from .types import DataType, Finding
from .wordlists import fold, read_words, words

_WORD = re.compile(r"[^\W\d_]+(?:['-][^\W\d_]+)*")

# Longer titles first. "Dr." can stand between "Frau" and the name.
_TITLE = re.compile(
    r"(?<!\w)(?:Mrs|Mr|Ms|Miss|Mx|Sir|Dame|Lord|Lady|Dr|Prof(?:essor|esseur)?|Herrn?|Frau|"
    r"Monsieur|Madame|Mademoiselle|Mme|Mlle|MM?|Se[ñn]or(?:a|ita)?|Sr(?:a|ta)?|Do[ñn]a|Don|"
    r"señor(?:a|ita)?|doña|monsieur|madame|mademoiselle|Dipl\.-Ing|Ing|Mag)(?:\.|(?=[ \t]))"
    r"(?:[ \t]*(?:Dr|Prof|med|jur|h\.?c|Ing)\.)*[ \t]+",
)
_LABEL = re.compile(
    r"(?<!\w)(?:(?:full|first|last|given|family|maiden)?[ ]?name|surname|contact(?:[ ]person)?|"
    r"employee|customer|patient|applicant|policy[ ]?holder|insured|claimant|tenant|author|manager|"
    r"signed(?:[ ]by)?|approved[ ]by|prepared[ ]by|reviewed[ ]by|reported[ ]by|written[ ]by|"
    r"attention|attn|c/o|from|to|cc|dear|hello|hi|regards|sincerely|yours|"
    r"vorname|nachname|familienname|ansprechpartner(?:in)?|mitarbeiter(?:in)?|kund(?:e|in)|"
    r"patient(?:in)?|antragsteller(?:in)?|versicherte[rn]?|verfasser(?:in)?|"
    r"unterzeichnet(?:[ ]von)?|"
    r"genehmigt[ ]von|erstellt[ ]von|geprüft[ ]von|z\.[ ]?hd\.|lieber?|liebes|hallo|grüßen|grüsse|"
    r"nom|prénom|nom[ ]de[ ]famille|salarié|client|cliente|signé[ ]par|approuvé[ ]par|rédigé[ ]par|"
    r"cher|chère|bonjour|cordialement|"
    r"nombre|apellidos?|contacto|empleado|empleada|solicitante|firmado[ ]por|aprobado[ ]por|"
    r"estimad[oa]|querid[oa]|hola|saludos)(?!\w)",
    re.I,
)
#: Labels that name a person only with a colon or a line break behind them.
_WEAK_LABELS = words(
    """
    ansprechpartner ansprechpartnerin antragsteller antragstellerin apellido apellidos
    applicant attention author cc claimant client cliente contact contacto cordialement
    customer empleada empleado employee familienname from grüsse grüßen insured kunde kundin
    manager mitarbeiter mitarbeiterin nachname name nom nombre patient patientin
    policyholder prénom regards salarié saludos signed sincerely solicitante surname tenant
    to verfasser verfasserin versicherte versicherten versicherter vorname yours
    """
)
_COLUMN = re.compile(
    r"\b(?:name|employee|customer|contact|patient|author|manager|owner|applicant|claimant|"
    r"mitarbeiter(?:in)?|kunde|ansprechpartner|vorname|nachname|nom|prénom|nombre|apellidos?|"
    r"empleado|contacto|responsable)\b",
    re.I,
)
_NOT_A_PERSON_COLUMN = re.compile(
    r"\b(?:file|product|company|project|plan|policy|model|brand|street|city|country|firm|user|"
    r"host|server|domain|field|column|table|item|article|datei|produkt|firma|projekt|ort|land|"
    r"fichier|produit|société|projet|ville|pays|archivo|producto|empresa|proyecto|ciudad|país|"
    r"id|no|number|nummer|type|code|count)\b",
    re.I,
)

_PARTICLES = words(
    """
    al bin da de del della den der di dos du e el ibn la le ten ter van vom von y zu zur
    """
)


@dataclass(frozen=True, slots=True)
class _Token:
    text: str
    start: int
    end: int

    @property
    def is_name_like(self) -> bool:
        """Starts with a capital, and is no short form such as "HR" or "LoRA"."""
        if not self.text[0].isupper() or (len(self.text) <= 3 and self.text.isupper()):
            return False
        return self.text.isupper() or not self.text[-2:].isupper()


@lru_cache(maxsize=1)
def _blocked() -> frozenset[str]:
    return _folded("not_names.txt")


@lru_cache(maxsize=1)
def _ambiguous() -> frozenset[str]:
    return _folded("ambiguous_given_names.txt")


@lru_cache(maxsize=1)
def _given_names() -> frozenset[str]:
    # Wikidata lists many surnames as given names too, such as Smith. Without the rule
    # below, "Smith Chart" would be a person.
    names = read_words("given_names_wikidata.txt") - read_words("surnames_us_1990.txt")
    names |= read_words("given_names_us_1990.txt") | _folded("given_names_more.txt")
    return names - (_blocked() - _ambiguous())


@lru_cache(maxsize=1)
def _common_given_names() -> frozenset[str]:
    """Names that are frequent enough to count without a surname behind them."""
    names = read_words("given_names_us_1990.txt", section="common")
    names |= _folded("given_names_more.txt")
    return frozenset(name for name in names - _blocked() - _ambiguous() if len(name) > 2)


@lru_cache(maxsize=1)
def _surnames() -> frozenset[str]:
    ordinary = _blocked() | _ambiguous() - {"martin", "jackson", "king"}
    return (read_words("surnames_us_1990.txt") | read_words("surnames_wikidata.txt")) - ordinary


def _folded(name: str) -> frozenset[str]:
    return frozenset(fold(word) for word in read_words(name))


def find_names(
    text: str,
    email_names: Iterable[tuple[str, str]] = (),
    taken: Iterable[tuple[int, int]] = (),
) -> Iterator[Finding]:
    """Find names of people.

    ``email_names`` holds given name and surname pairs read from addresses such as
    ``mara.example@example.com``, which make the same words in the text a name.
    ``taken`` holds the ranges of other finds. Words in them say nothing about names.
    """
    tokens = [_Token(m.group(), m.start(), m.end()) for m in _WORD.finditer(text)]
    starts = {token.start: index for index, token in enumerate(tokens)}
    first_pass = list(_from_titles(text, tokens, starts))
    first_pass += _from_labels(text, tokens, starts)
    first_pass += _from_lists(text, tokens)
    first_pass += _from_emails(text, tokens, email_names)
    first_pass += _single_given_names(tokens)
    yield from first_pass
    taken_starts = {place for start, end in taken for place in range(start, end)}
    free = [token for token in tokens if token.start not in taken_starts]
    yield from _repeats(free, first_pass, text)


def is_person_column(header: str) -> bool:
    """Whether the cells under this table header, or the value of this field, are names."""
    return bool(_COLUMN.search(header)) and not _NOT_A_PERSON_COLUMN.search(header)


def looks_like_a_name(value: str) -> bool:
    """For a cell or a form field that should hold a name."""
    words = _WORD.findall(value)
    return (
        0 < len(words) <= 6
        and any(word[0].isupper() for word in words)
        and not any(char.isdigit() for char in value)
        and not any(fold(word) in _blocked() for word in words)
    )


def names_in_email(address: str) -> tuple[str, str] | None:
    """``mara.example@…`` gives ``("mara", "example")``."""
    parts = re.split(r"[._-]", address.partition("@")[0])
    if len(parts) == 2 and all(len(part) > 1 and part.isalpha() for part in parts):
        return fold(parts[0]), fold(parts[1])
    return None


def _follows(text: str, left: _Token, right: _Token) -> bool:
    """Whether only a space, or an initial's full stop and a space, stands between."""
    between = text[left.end : right.start]
    if between in (" ", "  ", "\u00a0", "\t"):
        return True
    return len(left.text) <= 2 and between in (". ", ".")


def _name_run(text: str, tokens: Sequence[_Token], first: int, most: int = 4) -> int:
    """Index behind the last word of a name that starts at ``first``."""
    index, words = first, 0
    while index < len(tokens) and words < most:
        token = tokens[index]
        if index > first and not _follows(text, tokens[index - 1], token):
            break
        if token.text in _PARTICLES:
            index += 1
            continue
        if not (token.is_name_like or (len(token.text) == 1 and token.text.isupper())):
            break
        folded = fold(token.text)
        if folded in _blocked() and not (index == first and folded in _ambiguous()):
            break
        words += 1
        index += 1
    while index > first and tokens[index - 1].text in _PARTICLES:
        index -= 1
    return index


def _found(tokens: Sequence[_Token], first: int, behind: int, rule: str) -> Finding:
    return Finding(tokens[first].start, tokens[behind - 1].end, DataType.PERSON, rule)


def _from_titles(text: str, tokens: Sequence[_Token], starts: dict[int, int]) -> Iterator[Finding]:
    for match in _TITLE.finditer(text):
        first = starts.get(match.end())
        if first is None or not tokens[first].text[0].isupper():
            continue
        title = match.group().strip(" \t.")
        if title in ("M", "MM", "Don", "Lord", "Lady", "Sir", "Mag", "Ing") and not (
            _is_known(tokens[first].text) or _name_run(text, tokens, first) - first >= 2
        ):
            continue
        behind = _name_run(text, tokens, first)
        if behind > first:
            # The title goes too, because it says whether the person is a man or a woman.
            end = tokens[behind - 1].end
            yield Finding(match.start(), end, DataType.PERSON, "name_after_title")


def _from_labels(text: str, tokens: Sequence[_Token], starts: dict[int, int]) -> Iterator[Finding]:
    for match in _LABEL.finditer(text):
        between = re.compile(r"[ \t]*[:,]?[ \t]*(?:\n[ \t]*)?").match(text, match.end())
        assert between is not None
        gap = between.group()
        if not gap:
            continue
        weak = " ".join(match.group().casefold().split()) in _WEAK_LABELS
        if weak and ":" not in gap and "\n" not in gap:
            continue
        first = starts.get(between.end())
        if first is None:
            continue
        behind = _name_run(text, tokens, first)
        words = [token for token in tokens[first:behind] if token.text not in _PARTICLES]
        if not words or _runs_on(text, tokens, behind):
            continue
        known = any(_is_known(token.text) for token in words)
        if known or (len(words) >= 2 and not _is_sentence_start(text, tokens, behind)):
            yield _found(tokens, first, behind, "name_after_label")


def _runs_on(text: str, tokens: Sequence[_Token], behind: int) -> bool:
    """The words go on with a blocked word: "Contact: Mara Service Desk"."""
    return (
        0 < behind < len(tokens)
        and _follows(text, tokens[behind - 1], tokens[behind])
        and tokens[behind].is_name_like
        and fold(tokens[behind].text) in _blocked()
    )


def _is_sentence_start(text: str, tokens: Sequence[_Token], behind: int) -> bool:
    """Lower-case words follow at once, so this may be the start of a sentence."""
    return (
        behind < len(tokens)
        and _follows(text, tokens[behind - 1], tokens[behind])
        and tokens[behind].text[0].islower()
    )


def _is_known(word: str) -> bool:
    return fold(word) in _given_names() or fold(word) in _surnames()


def _is_given(word: str) -> bool:
    folded = fold(word)
    if folded in _given_names():
        return True
    parts = folded.split("-")
    return len(parts) == 2 and all(part in _given_names() for part in parts)


def _from_lists(text: str, tokens: Sequence[_Token]) -> Iterator[Finding]:
    index = 0
    while index < len(tokens):
        behind = _list_match(text, tokens, index)
        if behind is None:
            index += 1
            continue
        yield _found(tokens, index, behind, "name_from_list")
        index = behind


def _list_match(text: str, tokens: Sequence[_Token], index: int) -> int | None:
    token = tokens[index]
    if not token.text[0].isupper():
        return None
    behind = _name_run(text, tokens, index)
    words = [t for t in tokens[index:behind] if t.text not in _PARTICLES]
    if len(token.text) == 1:
        # "M. Example": an initial and a known surname
        if len(words) == 2 and text[token.end] == "." and fold(words[1].text) in _surnames():
            return behind
        return None
    if _is_given(token.text) and len(words) >= 2 and not _runs_on(text, tokens, behind):
        last = words[-1]
        if fold(token.text) not in _ambiguous():
            return behind
        if any(fold(word.text) in _surnames() for word in words[1:]) and len(last.text) > 1:
            return behind
        return None
    return _surname_first(text, tokens, index)


def _surname_first(text: str, tokens: Sequence[_Token], index: int) -> int | None:
    """ "Example, Mara": anywhere for a known surname, else only as an entry of a list."""
    token = tokens[index]
    if index + 1 == len(tokens) or not token.is_name_like or fold(token.text) in _blocked():
        return None
    following = tokens[index + 1]
    if text[token.end : following.start] != ", " or not following.text[0].isupper():
        return None
    folded = fold(following.text)
    if folded not in _given_names() or folded in _ambiguous():
        return None
    end = _name_run(text, tokens, index + 1, most=2)
    goes_on = end < len(tokens) and _follows(text, tokens[end - 1], tokens[end])
    if fold(token.text) in _surnames():
        return None if goes_on and tokens[end].text[0].isupper() else end
    before = text[max(0, token.start - 20) : token.start].rstrip(" \t")[-1:]
    is_entry = before in ("", "\n", ";", "|", ":") and not goes_on
    return end if is_entry else None


def _single_given_names(tokens: Sequence[_Token]) -> Iterator[Finding]:
    """A frequent given name that stands alone, as in "Joanna will call you"."""
    lower = {token.text for token in tokens if token.text[0].islower()}
    for token in tokens:
        word = token.text
        if word.istitle() and word.casefold() not in lower and fold(word) in _common_given_names():
            yield Finding(token.start, token.end, DataType.PERSON, "single_given_name")


def _from_emails(
    text: str, tokens: Sequence[_Token], email_names: Iterable[tuple[str, str]]
) -> Iterator[Finding]:
    pairs = {pair for given, last in email_names for pair in ((given, last), (last, given))}
    if not pairs:
        return
    for left, right in pairwise(tokens):
        if (fold(left.text), fold(right.text)) in pairs and text[left.end : right.start] in (
            " ",
            ", ",
        ):
            yield Finding(left.start, right.end, DataType.PERSON, "name_from_email")


def _repeats(tokens: Sequence[_Token], found: Sequence[Finding], text: str) -> Iterator[Finding]:
    """Words of a name that was found stand for the same person elsewhere in the text."""
    covered = {position for item in found for position in range(item.start, item.end)}
    known: dict[str, set[int]] = {}
    for number, item in enumerate(found):
        for match in _WORD.finditer(text, item.start, item.end):
            word = match.group()
            if len(word) >= 3 and word not in _PARTICLES:
                known.setdefault(word, set()).add(number)
    if not known:
        return
    lower = {token.text for token in tokens if token.text[0].islower()}
    usable = {
        word
        for word in known
        if word.casefold() not in lower
        and fold(word) not in _ambiguous()
        and fold(word) not in _blocked()
    }
    left: _Token | None = None
    start = 0
    for token in tokens:
        if token.start in covered or token.text not in usable:
            continue
        joined = (
            left is not None
            and text[left.end : token.start] in (" ", ", ")
            and known[left.text] & known[token.text]
        )
        if left is not None and not joined:
            yield Finding(start, left.end, DataType.PERSON, "name_repeated")
        if not joined:
            start = token.start
        left = token
    if left is not None:
        yield Finding(start, left.end, DataType.PERSON, "name_repeated")
