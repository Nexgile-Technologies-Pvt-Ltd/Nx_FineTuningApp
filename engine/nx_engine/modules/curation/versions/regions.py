"""Where a document applies, and how much of one area another one covers.

An area is a country, a group of countries, or a text that a person typed, such as "Plant
Cologne". Of a typed text nobody knows how it relates to a country, and the app says so.

Two letters such as "DE" in a file name are not read as an area. They can also be the
language of the text, and "IT" is a department.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence
from enum import StrEnum

EVERYWHERE = "WORLD"

#: The first name is the one that the app shows. The others are German, French and Spanish.
#: Names that also mean something else are left out: Georgia, Jordan, and "Island" for Iceland.
_NAMES = {
    EVERYWHERE: "Everywhere|Worldwide|Global|Weltweit|Monde entier|Todo el mundo",
    "EU": "European Union|EU|Europäische Union|Union européenne|Unión Europea",
    "EEA": "European Economic Area|EEA|Europäischer Wirtschaftsraum|EWR"
    "|Espace économique européen|Espacio Económico Europeo",
    "DACH": "DACH",
    "AT": "Austria|Österreich|Autriche",
    "AU": "Australia|Australien|Australie",
    "BE": "Belgium|Belgien|Belgique|Bélgica",
    "BG": "Bulgaria|Bulgarien|Bulgarie",
    "BR": "Brazil|Brasilien|Brésil|Brasil",
    "CA": "Canada|Kanada|Canadá",
    "CH": "Switzerland|Schweiz|Suisse|Suiza",
    "CL": "Chile",
    "CN": "China|Chine",
    "CO": "Colombia|Kolumbien|Colombie",
    "CY": "Cyprus|Zypern|Chypre|Chipre",
    "CZ": "Czech Republic|Czechia|Tschechien|Tchéquie|République tchèque|Chequia|República Checa",
    "DE": "Germany|Deutschland|Allemagne|Alemania",
    "DK": "Denmark|Dänemark|Danemark|Dinamarca",
    "EE": "Estonia|Estland|Estonie",
    "ES": "Spain|Spanien|Espagne|España",
    "FI": "Finland|Finnland|Finlande|Finlandia",
    "FR": "France|Frankreich|Francia",
    "GB": "United Kingdom|UK|Great Britain|Vereinigtes Königreich|Großbritannien|Royaume-Uni"
    "|Reino Unido",
    "GR": "Greece|Griechenland|Grèce|Grecia",
    "HR": "Croatia|Kroatien|Croatie|Croacia",
    "HU": "Hungary|Ungarn|Hongrie|Hungría",
    "IE": "Ireland|Irland|Irlande|Irlanda",
    "IL": "Israel|Israël",
    "IN": "India|Indien|Inde",
    "IS": "Iceland|Islande|Islandia",
    "IT": "Italy|Italien|Italie|Italia",
    "JP": "Japan|Japon|Japón",
    "KR": "South Korea|Südkorea|Corée du Sud|Corea del Sur",
    "LI": "Liechtenstein",
    "LT": "Lithuania|Litauen|Lituanie|Lituania",
    "LU": "Luxembourg|Luxemburg|Luxemburgo",
    "LV": "Latvia|Lettland|Lettonie|Letonia",
    "MT": "Malta",
    "MX": "Mexico|Mexiko|Mexique|México",
    "NL": "Netherlands|The Netherlands|Niederlande|Pays-Bas|Países Bajos",
    "NO": "Norway|Norwegen|Norvège|Noruega",
    "NZ": "New Zealand|Neuseeland|Nouvelle-Zélande|Nueva Zelanda",
    "PL": "Poland|Polen|Pologne|Polonia",
    "PT": "Portugal",
    "RO": "Romania|Rumänien|Roumanie|Rumania|Rumanía",
    "SE": "Sweden|Schweden|Suède|Suecia",
    "SG": "Singapore|Singapur|Singapour",
    "SI": "Slovenia|Slowenien|Slovénie|Eslovenia",
    "SK": "Slovakia|Slowakei|Slovaquie|Eslovaquia",
    "TR": "Türkiye|Turkey|Türkei|Turquie|Turquía",
    "UA": "Ukraine|Ucrania",
    "US": "United States|United States of America|USA|Vereinigte Staaten|États-Unis|Estados Unidos",
    "ZA": "South Africa|Südafrika|Afrique du Sud|Sudáfrica",
}
_EU = frozenset(
    {
        "AT",
        "BE",
        "BG",
        "CY",
        "CZ",
        "DE",
        "DK",
        "EE",
        "ES",
        "FI",
        "FR",
        "GR",
        "HR",
        "HU",
        "IE",
        "IT",
        "LT",
        "LU",
        "LV",
        "MT",
        "NL",
        "PL",
        "PT",
        "RO",
        "SE",
        "SI",
        "SK",
    }
)
_GROUPS = {
    "EU": _EU,
    "EEA": _EU | {"IS", "LI", "NO"},
    "DACH": frozenset({"DE", "AT", "CH"}),
}
#: Names that hold the name of a country and mean something else.
_OTHERS = (
    "Northern Ireland",
    "Nordirland",
    "Irlande du Nord",
    "Irlanda del Norte",
    "New Mexico",
    "Nuevo México",
    "Indiana",
)

_CODES = {name.casefold(): code for code, names in _NAMES.items() for name in names.split("|")}
_WORDS = sorted(
    [*(name for names in _NAMES.values() for name in names.split("|")), *_OTHERS],
    key=len,
    reverse=True,
)
_KNOWN = r"(?<![^\W_])(?:" + "|".join(re.escape(word) for word in _WORDS) + r")(?![^\W_])"
#: In a sentence, a country has a capital letter. In a file name it often has none.
_IN_TEXT = re.compile(_KNOWN)
_IN_NAME = re.compile(_KNOWN.replace(r"\ ", r"[\s_.\-]+"), re.I)
_GAP = re.compile(r"[\s_.\-]+")


class Cover(StrEnum):
    """How much of the area of an old document a new one covers."""

    ALL = "all"
    PART = "part"
    NONE = "none"
    #: Only one of them names an area, or nobody knows how the two relate.
    UNKNOWN = "unknown"


def find(text: str, *, is_name: bool = False) -> Iterator[tuple[str, re.Match[str]]]:
    """The areas that a text names, each with its place."""
    for match in (_IN_NAME if is_name else _IN_TEXT).finditer(text):
        code = _CODES.get(match[0].casefold()) or _CODES.get(_GAP.sub(" ", match[0]).casefold())
        if code is not None:
            yield code, match


def without_regions(name: str) -> str:
    return _IN_NAME.sub(" ", name)


def read(typed: Iterable[str]) -> tuple[str, ...]:
    """What a person typed, as codes where the app knows the area."""
    found = []
    for text in typed:
        plain = " ".join(text.split())
        if plain:
            code = plain if plain in _NAMES else _CODES.get(plain.casefold(), plain)
            found.append(code)
    return tuple(dict.fromkeys(found))


def names(regions: Iterable[str]) -> list[str]:
    """How the app shows areas."""
    return [_NAMES[code].split("|")[0] if code in _NAMES else code for code in regions]


def cover(new: Sequence[str], old: Sequence[str]) -> Cover:
    """How much of the area of `old` the document with the area `new` covers.

    When neither document names an area, both are taken to apply in the same one.
    """
    if not new or not old:
        return Cover.ALL if not new and not old else Cover.UNKNOWN
    if EVERYWHERE in new:
        return Cover.ALL
    if EVERYWHERE in old:
        return Cover.PART
    ours, theirs = _parts(new), _parts(old)
    if theirs <= ours:
        return Cover.ALL
    if theirs & ours:
        return Cover.PART
    return Cover.UNKNOWN if any(part not in _NAMES for part in ours | theirs) else Cover.NONE


def _parts(regions: Iterable[str]) -> frozenset[str]:
    """Countries, and typed texts without regard to capital letters."""
    found: set[str] = set()
    for region in regions:
        found |= _GROUPS.get(region) or {region if region in _NAMES else region.casefold()}
    return frozenset(found)
