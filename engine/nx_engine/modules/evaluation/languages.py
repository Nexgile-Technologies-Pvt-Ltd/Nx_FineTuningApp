"""Which language the cases of a test set are in, as a cautious guess.

It only decides whether a report says "the public tests do not cover your language", so it
knows few languages and prefers to say nothing. Curation has its own list for its own need:
there, a wrong guess would hide personal data.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable

NAMES = {
    "en": "English",
    "de": "German",
    "fr": "French",
    "es": "Spanish",
    "it": "Italian",
    "pt": "Portuguese",
    "nl": "Dutch",
    "pl": "Polish",
    "sv": "Swedish",
    "da": "Danish",
    "ja": "Japanese",
    "ko": "Korean",
    "zh": "Chinese",
    "ar": "Arabic",
    "he": "Hebrew",
    "ru": "Russian",
    "el": "Greek",
    "hi": "Hindi",
}
_WORDS = {
    "en": "the and of to is that for with are how what which when does do can my i you should",
    "de": "der die das und ist nicht mit den von für auf ein eine wie was wann ich wird kann im",
    "fr": "le les des est une dans pour que qui sur avec quel quelle comment je vous du au et",
    "es": "el los las del una por para que cómo qué cuál es se con cuándo puedo mi y en",
    "it": "il che di per una sono della come quale quando gli nel è posso con cosa",
    "pt": "os uma para não com que como qual quando do da é são posso meu em",
    "nl": "het een van en is dat op te voor niet hoe wat wanneer welke ik kan mijn de",
    "pl": "jest nie się jak co czy kiedy dla na do jaki jaka mogę w z",
    "sv": "och att det som är på för med hur vad när vilken jag kan inte en",
    "da": "og at det som er på for med hvordan hvad hvornår hvilken jeg kan ikke en",
}
_OWNERS: dict[str, list[str]] = {}
for _code, _words in _WORDS.items():
    for _word in _words.split():
        _OWNERS.setdefault(_word, []).append(_code)

_WORD = re.compile(r"[^\W\d_]+")
_SCRIPTS = (
    ("ja", re.compile("[\u3040-\u30ff]")),
    ("ko", re.compile("[\uac00-\ud7af]")),
    ("zh", re.compile("[\u4e00-\u9fff]")),
    ("ar", re.compile("[\u0600-\u06ff]")),
    ("he", re.compile("[\u0590-\u05ff]")),
    ("ru", re.compile("[\u0400-\u04ff]")),
    ("el", re.compile("[\u0370-\u03ff]")),
    ("hi", re.compile("[\u0900-\u097f]")),
)
SHARE = 0.2
"""A language counts from this share of the texts on, so one quote does not name a language."""


def languages_of(texts: Iterable[str], *, share: float = SHARE) -> list[str]:
    """The codes of the languages that at least `share` of the texts is in, the largest first."""
    found = Counter(code for text in texts if (code := _language_of(text)) is not None)
    total = sum(found.values())
    return [code for code, count in found.most_common() if count >= share * total]


def _language_of(text: str) -> str | None:
    letters = sum(char.isalpha() for char in text)
    for code, script in _SCRIPTS:
        if letters and len(script.findall(text)) >= letters / 3:
            return code
    votes: Counter[str] = Counter()
    for word in _WORD.findall(text.lower()):
        votes.update(_OWNERS.get(word, ()))
    best = votes.most_common(2)
    if not best or best[0][1] < 2 or (len(best) > 1 and best[0][1] == best[1][1]):
        return None
    return best[0][0]


def in_words(codes: Iterable[str]) -> str:
    names = [NAMES.get(code, code) for code in codes]
    if len(names) < 2:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"
