"""Patterns that are ready to use. They look at the form of a value, and at its check digits."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from nx_engine.modules.serving.guard.patterns import Pattern


class ReadyFinder(StrEnum):
    EMAIL = "email"
    PHONE = "phone"
    """Only with the code of the country, such as +49 30 901820. Without it, any number that is
    long enough would fit."""
    CARD = "card"
    IBAN = "iban"
    SECRET = "secret"
    """Keys that say what they are by their first letters, and private keys."""


@dataclass(frozen=True, slots=True)
class _Form:
    pattern: str
    is_real: Callable[[str], int | None] | None = None


def _card(value: str) -> int | None:
    """The check digit by Luhn, ISO/IEC 7812-1."""
    digits = [int(letter) for letter in value if letter.isdigit()]
    if len(set(digits)) == 1:
        return None  # 0000 0000 0000 0000 also passes the calculation.
    doubled = [2 * d - 9 * (d > 4) if at % 2 else d for at, d in enumerate(reversed(digits))]
    return len(value) if sum(doubled) % 10 == 0 else None


_IBAN_LENGTHS = {
    "AD": 24, "AT": 20, "BE": 16, "BG": 22, "CH": 21, "CY": 28, "CZ": 24, "DE": 22, "DK": 18,
    "EE": 20, "ES": 24, "FI": 18, "FR": 27, "GB": 22, "GI": 23, "GR": 27, "HR": 21, "HU": 28,
    "IE": 22, "IS": 26, "IT": 27, "LI": 21, "LT": 20, "LU": 20, "LV": 21, "MC": 27, "MT": 31,
    "NL": 18, "NO": 15, "PL": 28, "PT": 25, "RO": 24, "SE": 24, "SI": 19, "SK": 24, "SM": 27,
    "VA": 22,
}  # fmt: skip
"""The countries of SEPA, from the registry of SWIFT."""


def _iban(value: str) -> int | None:
    """The check digits of ISO 13616. A pattern cannot know how long the value is, and could
    take some capital letters behind it too."""
    if (length := _IBAN_LENGTHS.get(value[:2])) is None:
        return None
    letters = 0
    for end, letter in enumerate(value, start=1):
        letters += letter != " "
        if letters == length:
            turned = value[:end].replace(" ", "")
            turned = turned[4:] + turned[:4]
            number = int("".join(str(int(it, 36)) for it in turned))
            return end if number % 97 == 1 else None
    return None


_FORMS = {
    ReadyFinder.EMAIL: _Form(
        r"[A-Za-z0-9._%+-]{1,64}@(?:[A-Za-z0-9-]{1,63}\.){1,5}[A-Za-z]{2,24}\b"
    ),
    ReadyFinder.PHONE: _Form(r"\+[1-9](?:[ ()/.-]{0,2}\d){7,14}\b"),
    ReadyFinder.CARD: _Form(r"\b\d(?:[ -]?\d){12,18}\b", _card),
    ReadyFinder.IBAN: _Form(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]){11,27}\b", _iban),
    ReadyFinder.SECRET: _Form(
        r"-----BEGIN [A-Z ]{0,30}PRIVATE KEY-----"
        r"|\b(?:sk-[A-Za-z0-9_-]{20,200}|gh[pousr]_[A-Za-z0-9]{36,80}|github_pat_[A-Za-z0-9_]{22,90}"
        r"|glpat-[A-Za-z0-9_-]{20,60}|A(?:KIA|SIA)[A-Z0-9]{16}|xox[abprs]-[A-Za-z0-9-]{10,200}"
        r"|AIza[A-Za-z0-9_-]{35}|hf_[A-Za-z0-9]{30,60})"
    ),
}


def pattern(which: ReadyFinder) -> Pattern:
    form = _FORMS[which]
    return Pattern(form.pattern, is_real=form.is_real)
