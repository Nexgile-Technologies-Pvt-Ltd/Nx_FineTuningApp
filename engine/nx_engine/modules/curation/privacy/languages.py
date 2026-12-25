"""Which languages the detectors support, and a cautious guess for a text without one."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence

#: Languages with word lists for names, addresses, dates of birth and passwords.
SUPPORTED = ("en", "de", "fr", "es")

TITLES = {
    "en": "English",
    "de": "German",
    "fr": "French",
    "es": "Spanish",
    "it": "Italian",
    "pt": "Portuguese",
    "nl": "Dutch",
    "pl": "Polish",
    "ja": "Japanese",
    "zh": "Chinese",
    "ko": "Korean",
    "ar": "Arabic",
    "he": "Hebrew",
    "ru": "Russian",
    "uk": "Ukrainian",
    "el": "Greek",
    "th": "Thai",
    "hi": "Hindi",
    "und": "an unknown language",
}

# Words that are frequent in one language and rare in the others. The unsupported
# languages are here so that their texts are not taken for a supported one.
_WORDS = {
    "en": "the and of to is that for with this are be by from not it as was which",
    "de": "der die und das ist nicht mit den von für auf ein eine werden im dem sich zu",
    "fr": "le les et des est une dans pour que qui sur par avec pas au du vous sont",
    "es": "el los las del y en una por con para que es se su al como más está",
    "it": "il di che è per una sono con non della gli nel alla dei le più anche",
    "pt": "o os as do da em um uma para com não que é dos das ao mais são",
    "nl": "de het een van en is dat op te zijn met voor niet aan er ook worden",
    "pl": "w i na z do się nie że jest to o jak po przez od oraz dla są",
}
_OWNERS: dict[str, list[str]] = {}
for _code, _words in _WORDS.items():
    for _word in _words.split():
        _OWNERS.setdefault(_word, []).append(_code)

_WORD = re.compile(r"[^\W\d_]+")
_SCRIPTS = (
    ("ja", re.compile("[\u3040-\u30ff]")),
    ("ko", re.compile("[\uac00-\ud7af\u1100-\u11ff]")),
    ("zh", re.compile("[\u4e00-\u9fff]")),
    ("ar", re.compile("[\u0600-\u06ff]")),
    ("he", re.compile("[\u0590-\u05ff]")),
    ("ru", re.compile("[\u0400-\u04ff]")),
    ("el", re.compile("[\u0370-\u03ff]")),
    ("th", re.compile("[\u0e00-\u0e7f]")),
    ("hi", re.compile("[\u0900-\u097f]")),
)
#: From this share of the letters on, another script counts as a language of the text.
_SCRIPT_SHARE = 0.1
#: A guess from words needs at least this many known words.
_FEWEST_WORDS = 3


def title(code: str) -> str:
    return TITLES.get(code, code)


def languages_of(text: str, declared: Sequence[str] = ()) -> tuple[str, ...]:
    """The languages of a text: what the parser said, plus every script that is used.

    Gives ``("und",)`` when nothing is known. A short text without known words, such
    as a table of numbers, is ``und`` too, because a guess would hide a gap.
    """
    found = [code.lower().split("-")[0] for code in declared if code and code != "und"]
    letters = sum(char.isalpha() for char in text)
    others = 0
    for code, script in _SCRIPTS:
        count = len(script.findall(text))
        others += count
        if code == "zh" and "ja" in found:
            continue  # Japanese uses Chinese characters as well
        if letters and count / letters >= _SCRIPT_SHARE:
            found.append(code)
    if not declared and letters and (letters - others) / letters >= _SCRIPT_SHARE:
        found.append(_guess_latin(text))
    known = tuple(dict.fromkeys(found))
    return known or ("und",)


def _guess_latin(text: str) -> str:
    votes: defaultdict[str, float] = defaultdict(float)
    for word in _WORD.findall(text.lower()):
        owners = _OWNERS.get(word, ())
        for code in owners:
            votes[code] += 1 / len(owners)
    best = sorted(votes.items(), key=lambda vote: -vote[1])[:2]
    if not best or best[0][1] < _FEWEST_WORDS:
        return "und"
    if len(best) > 1 and best[0][1] < best[1][1] * 1.2:
        return "und"
    return best[0][0]


def unsupported(codes: Sequence[str]) -> tuple[str, ...]:
    return tuple(code for code in codes if code not in SUPPORTED)
