"""Contact details, addresses, dates of birth, account numbers and identity numbers."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable, Iterator

from . import checksums
from .types import DataType, Finding

# ---- Email ------------------------------------------------------------------------

_LOCAL = r"[^\W_](?:[\w.%+'-]{0,62}[\w-])?"
_EMAIL = re.compile(
    rf"(?<![\w.%+-]){_LOCAL}@(?:[^\W_](?:[\w-]{{0,61}}[^\W_])?\.){{1,8}}[^\W\d_]{{2,24}}(?![\w-])"
)
# "mara (at) example (dot) com" and "mara @ example . com"
_AT = (
    r"(?:[ \t]*[\[({][ \t]*(?:at|ät|@|arroba|arobase)[ \t]*[\])}][ \t]*"
    r"|[ \t]{1,3}@[ \t]{1,3}|[ \t]+at[ \t]+|@)"
)
_DOT = (
    r"(?:[ \t]*[\[({][ \t]*(?:dot|punkt|point|punto|\.)[ \t]*[\])}][ \t]*"
    r"|[ \t]{1,3}\.[ \t]{1,3}|[ \t]+dot[ \t]+|\.)"
)
_HIDDEN_EMAIL = re.compile(
    rf"(?<![\w.%+-]){_LOCAL}{_AT}(?:[^\W_][\w-]{{0,61}}{_DOT}){{1,4}}[a-z]{{2,24}}(?![\w-])", re.I
)
_SPELLED = re.compile(r"[\[({]|\bdot\b|[ \t]@", re.I)

# ---- Phone ------------------------------------------------------------------------

_GAP = r"[ \t./-]{0,3}"
_INTERNATIONAL = re.compile(
    rf"(?<![\w+])(?:\+|00)[1-9]\d{{0,2}}{_GAP}(?:\(0\){_GAP})?(?:\(?\d{{1,5}}\)?{_GAP}){{1,6}}\d{{2,}}(?!\w)"
)
_US_PHONE = re.compile(r"(?<![\w-])(?:1[ .-])?(?:\(\d{3}\)[ ]?|\d{3}[ .-])\d{3}[ .-]\d{4}(?![\w-])")
_NATIONAL = re.compile(
    r"(?<![\w.,/-])\(?0[1-9]\d{0,4}\)?(?:[ /-]{1,3}\d{2,8}){1,5}(?![\w-]|[.,]\d)"
)
_NAMED_PHONE = re.compile(
    r"\b(?:tel(?:e(?:phone|fon)|éfono|éphone)?|phone|mobile|mobil|cell|fax|handy|"
    r"durchwahl|portable|móvil|call|ring|rufnummer|ext(?:ension)?)\b\.?"
    r"(?:[ \t]*(?:(?:no|nr|number|nummer|num)\b|n°|nº)\.?)?"
    r"[ \t]*(?:at|on|unter|au|al)?[ \t]*[:=]?[ \t]*"
    r"(?P<value>\(?\+?\(?\d[\d \t()./-]{2,22}\d)(?!\w)",
    re.I,
)

# ---- Addresses --------------------------------------------------------------------

_CAP = r"[A-ZÀ-ÖØ-Þ][\w'.-]{0,30}"
_PLACE = r"[A-ZÀ-ÖØ-Þ][\w'-]{0,30}"
_ZIP_US = r"(?:,?[ \t\n]{1,3}[A-Z]{2}[ \t]{1,2}\d{5}(?:-\d{4})?)"
_ZIP_UK = r"(?:,?[ \t\n]{1,3}[A-Z]{1,2}\d[A-Z\d]?[ \t]?\d[A-Z]{2})"
_CITY = rf"(?:,?[ \t\n]{{1,3}}{_PLACE}(?:[ \t-]{_PLACE}){{0,2}})"
_ZIP_CITY = (
    r"(?:[,;]?[ \t\n]{1,3}(?:[A-Z]{1,2}-)?\d{5}[ \t]{1,2}"
    rf"{_PLACE}(?:[ \t-]{_PLACE}){{0,2}})"
)
_ADDRESSES = (
    (
        "address_en",
        re.compile(
            r"(?<![\w-])\d{1,5}[A-Za-z]?[ \t]{1,2}"
            r"(?:(?:[NSEW]\.?|North|South|East|West)[ \t])?"
            rf"(?:{_CAP}[ \t]{{1,2}}){{1,4}}"
            r"(?:Street|St|Road|Rd|Avenue|Ave|Lane|Ln|Drive|Dr|Boulevard|Blvd|Way|Court|Ct|"
            r"Square|Sq|Place|Pl|Terrace|Close|Crescent|Parkway|Pkwy|Highway|Hwy|Mews)\b\.?"
            r"(?:,?[ \t](?:Apt|Apartment|Flat|Suite|Ste|Unit|Floor|Fl|#)\.?[ \t]?[\w-]{1,6})?"
            rf"(?:{_CITY}?(?:{_ZIP_US}|{_ZIP_UK}))?"
        ),
    ),
    (
        "address_de",
        re.compile(
            r"(?<![\w-])(?:(?:Am|An der|Im|In der|Zum|Zur|Auf dem)[ \t])?"
            r"(?:[A-ZÄÖÜ][\wäöüß.-]{1,30}[ \t-]){0,3}"
            r"(?:[A-ZÄÖÜ][\wäöüß-]{0,30}(?:straße|strasse|str\.|weg|platz|allee|gasse|ring|damm|"
            r"ufer|chaussee|steig|markt)|(?:Straße|Strasse|Str\.|Weg|Platz|Allee|Gasse|Ring|Damm|"
            r"Ufer|Chaussee|Markt))[ \t]{1,2}\d{1,4}"
            r"(?:[ \t]?[a-z](?![\w]))?(?:[ \t]?-[ \t]?\d{1,4})?"
            rf"(?!\w){_ZIP_CITY}?"
        ),
    ),
    (
        "address_fr",
        re.compile(
            r"(?<![\w-])\d{1,4}(?:[ \t]?(?:bis|ter|quater))?,?[ \t]{1,2}"
            r"(?:rue|avenue|av\.|boulevard|bd|place|chemin|impasse|allée|quai|route|cours|square)"
            r"[ \t](?:(?:de[ \t]la|de[ \t]l'|de|du|des|d'|la|le|les|l'|et)[ \t]?){0,2}"
            rf"{_CAP}(?:[ \t-](?:(?:de|du|des|la|le)[ \t-])?{_CAP}){{0,3}}{_ZIP_CITY}?",
            re.I,
        ),
    ),
    (
        "address_es",
        re.compile(
            r"(?<![\w-])(?:Calle|C/|Avenida|Avda\.?|Av\.|Plaza|Pza\.?|Paseo|Camino|Carretera|"
            r"Ronda|Travesía)[ \t]{0,2}(?:(?:de[ \t]la|de[ \t]los|de|del|la|las|los|el)[ \t]){0,2}"
            rf"{_CAP}(?:[ \t](?:(?:de|del|la|y)[ \t]){{0,2}}{_CAP}){{0,3}}"
            r",?[ \t]{1,2}(?:n\.?º?[ \t]?|núm\.?[ \t]?)?\d{1,4}(?!\w)"
            rf"(?:,?[ \t]\d{{1,2}}\.?º(?:[ \t]?[A-Z](?!\w))?)?{_ZIP_CITY}?"
        ),
    ),
)

# ---- Dates of birth ---------------------------------------------------------------

_MONTH = (
    r"(?:jan(?:uary|uar|vier)?|feb(?:ruary|ruar)?|févr?(?:ier)?|mar(?:ch|s|zo)?|märz|apr(?:il)?|"
    r"avril|abril|may|mai|mayo|june?|juni|juin|junio|july?|juli|juillet|julio|aug(?:ust)?|août|"
    r"agosto|sept?(?:ember|embre|iembre)?|o[ck]t(?:ober|obre|ubre)?|nov(?:ember|embre|iembre)?|"
    r"de[cz](?:ember)?|déc(?:embre)?|dic(?:iembre)?|enero|febrero)\.?"
)
_DATE = (
    r"(?:\d{1,2}[./-][ ]?\d{1,2}[./-][ ]?(?:\d{4}|\d{2})|\d{4}[./-]\d{1,2}[./-]\d{1,2}"
    rf"|\d{{1,2}}(?:st|nd|rd|th|er|\.)?[ ](?:de[ ])?{_MONTH}[ ,]{{1,2}}(?:de[ ]|del[ ])?\d{{4}}"
    rf"|{_MONTH}[ ]\d{{1,2}}(?:st|nd|rd|th)?,?[ ]\d{{4}})"
)
_BIRTH = re.compile(
    r"\b(?:date[ ]of[ ]birth|birth[ ]?date|birthday|d\.?o\.?b\.?|born|geboren|geburtsdatum|"
    r"geburtstag|geb\.|née?|date[ ]de[ ]naissance|nacid[oa]|nacimiento)"
    rf"[^\d\n]{{0,30}}?(?P<value>{_DATE})(?!\d)",
    re.I,
)

# ---- Numbers ----------------------------------------------------------------------

_SPACED = r"[ \t\n-]{0,2}"
_IBAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?:[ \t\n]{0,2}[A-Z0-9]){11,30}")
_CARD = re.compile(
    rf"(?<![\w.,+-])(?<![A-Z]{{2}}\d{{2}}[ ])[2-6]\d{{3}}(?:{_SPACED}\d){{9,15}}(?![\w-]|[.,]\d)"
)
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w]|\.\d)")
_IPV6 = re.compile(r"(?<![\w:.])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![\w:])")
_VERSION_BEFORE = re.compile(
    r"(?:\b(?:versi[oó]n|release|build|ver|v|firmware|section|sección|"
    r"abschnitt|chapter)\b\.?|§)[ \t]*$",
    re.I,
)

_SSN = re.compile(r"(?<![\w-])(?!000|666|9)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?![\w-])")
_NINO = re.compile(
    r"(?<!\w)(?!BG|GB|KN|NK|NT|TN|ZZ)[A-CEGHJ-PR-TW-Z][A-CEGHJ-NPR-TW-Z]"
    r"(?:[ ]?\d{2}){3}[ ]?[A-D](?!\w)"
)
_GERMAN_TAX = re.compile(r"(?<![\w.,-])\d{2}[ ]?\d{3}[ ]?\d{3}[ ]?\d{3}(?![\w-]|[.,]\d)")
_FRENCH_SOCIAL = re.compile(
    r"(?<!\w)[12][ ]?\d{2}[ ]?(?:0[1-9]|1[0-2]|[2-9]\d)[ ]?(?:\d{2}|2[AB])[ ]?"
    r"\d{3}[ ]?\d{3}[ ]?\d{2}(?!\w)"
)
_SPANISH = re.compile(r"(?<!\w)(?:\d{2}\.?\d{3}\.?\d{3}|[XYZ][ -]?\d{7})[ -]?[A-Z](?!\w)", re.I)
_AADHAAR = re.compile(r"(?<![\w-])[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?![\w-])")
_PAN = re.compile(r"(?<!\w)[A-Z]{3}[ABCFGHLJPT][A-Z]\d{4}[A-Z](?!\w)")
_NAMED_ID = re.compile(
    r"\b(?:passport|reisepass|passeport|pasaporte|identity[ ]card|id[ ]card|personalausweis|"
    r"carte[ ]d'identité|driving[ ]licen[cs]e|driver'?s[ ]licen[cs]e|führerschein|"
    r"permis[ ]de[ ]conduire|social[ ]security|ssn|national[ ]insurance|tax[ ]id|steuer-?id|"
    r"steuernummer|sozialversicherungs(?:nummer|nr\.?)|dni|nie|nif|aadhaar|"
    r"employee|staff|personal-?|personnel|patient|matricule|empleado)\b"
    r"[ \t-]{0,2}(?:(?:no|nr|number|nummer|num|numéro|número|id)\b|n°|nº)?\.?"
    r"(?:(?:[ ][^\W\d_]{1,15}){1,4}(?=[ \t]*:))?"
    r"(?:[ \t]*[:=#][ \t]*|[ \t]+(?:is[ ]|ist[ ]|est[ ]|es[ ])?)"
    r"(?P<value>[A-Z0-9][A-Z0-9 ./-]{3,18}[A-Z0-9])(?!\w)",
    re.I,
)
_NAMED_ACCOUNT = re.compile(
    r"\b(?:account|acct|a/c|konto|kontonummer|compte|cuenta|routing|sort[ ]code|blz|"
    r"bankleitzahl)\b[ \t]{0,2}(?:(?:no|nr|number|nummer|num|numéro|número)\b|n°|nº)?\.?"
    r"(?:[ \t]*[:=#][ \t]*|[ \t]+(?:is[ ]|ist[ ]|est[ ]|es[ ])?)"
    r"(?P<value>\d(?:[ -]?\d){5,17})(?!\w)",
    re.I,
)


def find_emails(text: str) -> Iterator[Finding]:
    if "@" in text:
        for match in _EMAIL.finditer(text):
            yield Finding(*match.span(), DataType.EMAIL, "email")
    for match in _HIDDEN_EMAIL.finditer(text):
        if _SPELLED.search(match.group()):
            yield Finding(*match.span(), DataType.EMAIL, "email_spelled_out")


def find_phones(text: str) -> Iterator[Finding]:
    for rule, pattern in (("phone_international", _INTERNATIONAL), ("phone_us", _US_PHONE)):
        for match in pattern.finditer(text):
            if 7 <= len(checksums.digits_of(match.group())) <= 16:
                yield Finding(*match.span(), DataType.PHONE, rule)
    for match in _NATIONAL.finditer(text):
        value = match.group()
        if 7 <= len(checksums.digits_of(value)) <= 13 and not _is_date(value):
            yield Finding(*match.span(), DataType.PHONE, "phone_national")
    for match in _NAMED_PHONE.finditer(text):
        if 4 <= len(checksums.digits_of(match["value"])) <= 16 and not _is_date(match["value"]):
            yield Finding(*match.span("value"), DataType.PHONE, "phone_named")


def find_addresses(text: str) -> Iterator[Finding]:
    for rule, pattern in _ADDRESSES:
        for match in pattern.finditer(text):
            if rule == "address_fr" and not _has_capital_name(match.group()):
                continue
            yield Finding(*match.span(), DataType.ADDRESS, rule)


def find_birth_dates(text: str) -> Iterator[Finding]:
    for match in _BIRTH.finditer(text):
        yield Finding(*match.span("value"), DataType.DATE_OF_BIRTH, "date_of_birth")


def find_accounts(text: str) -> Iterator[Finding]:
    for match in _IBAN.finditer(text):
        end = _iban_end(match.group())
        if end:
            start = match.start()
            yield Finding(start, start + end, DataType.BANK_ACCOUNT, "iban")
    for match in _NAMED_ACCOUNT.finditer(text):
        yield Finding(*match.span("value"), DataType.BANK_ACCOUNT, "account_named")
    for match in _CARD.finditer(text):
        end = _card_end(match.group())
        if end:
            start = match.start()
            yield Finding(start, start + end, DataType.PAYMENT_CARD, "payment_card")


def find_ip_addresses(text: str) -> Iterator[Finding]:
    for match in _IPV4.finditer(text):
        before = text[max(0, match.start() - 12) : match.start()]
        if _is_host_address(match.group()) and not _VERSION_BEFORE.search(before):
            yield Finding(*match.span(), DataType.IP_ADDRESS, "ipv4")
    for match in _IPV6.finditer(text):
        if len(match.group()) > 6 and _is_host_address(match.group()):
            yield Finding(*match.span(), DataType.IP_ADDRESS, "ipv6")


def find_id_numbers(text: str) -> Iterator[Finding]:
    checks: tuple[tuple[str, re.Pattern[str], Callable[[str], bool]], ...] = (
        ("us_social_security", _SSN, lambda value: True),
        ("uk_national_insurance", _NINO, lambda value: True),
        ("german_tax_id", _GERMAN_TAX, _german_tax),
        ("french_social_security", _FRENCH_SOCIAL, _french_social),
        ("spanish_dni_nie", _SPANISH, _spanish),
        ("indian_aadhaar", _AADHAAR, lambda v: checksums.verhoeff(checksums.digits_of(v))),
        ("indian_pan", _PAN, lambda value: True),
    )
    for rule, pattern, is_real in checks:
        for match in pattern.finditer(text):
            if is_real(match.group()):
                yield Finding(*match.span(), DataType.ID_NUMBER, rule)
    for match in _NAMED_ID.finditer(text):
        value = _up_to_words(match["value"])
        if sum(char.isdigit() for char in value) >= 3:
            start = match.start("value")
            yield Finding(start, start + len(value), DataType.ID_NUMBER, "id_named")


def _up_to_words(value: str) -> str:
    """Keep the number and drop ordinary words behind it, as in "A1234567 and"."""
    kept = []
    for part in value.split(" "):
        if len(part) > 1 and part.isalpha() and not part.isupper():
            break
        kept.append(part)
    return " ".join(kept).rstrip(" ./-")


def _is_date(value: str) -> bool:
    return re.fullmatch(r"\(?\d{1,2}\)?[./ -]\d{1,2}[./ -](?:19|20)?\d{2}", value) is not None


def _has_capital_name(value: str) -> bool:
    """The pattern ignores case for "Rue" and "rue", so check the name by itself."""
    words = re.findall(r"[^\W\d_]+", value)
    return any(word[0].isupper() for word in words[1:])


# Length of the IBAN in some countries, https://iban.com/structure.html
_IBAN_LENGTHS = {
    **{"AT": 20, "BE": 16, "CH": 21, "CZ": 24, "DE": 22, "DK": 18, "ES": 24, "FI": 18},
    **{"FR": 27, "GB": 22, "IE": 22, "IT": 27, "LU": 20, "NL": 18, "NO": 15, "PL": 28},
    **{"PT": 25, "SE": 24},
}


def _iban_end(value: str) -> int | None:
    """The longest start of the match that is a valid IBAN, as a length.

    A number of the right length for its country counts as well, because a typing or
    reading error does not make an account less private.
    """
    places = [index for index, char in enumerate(value) if not char.isspace()]
    for count in range(min(len(places), 34), 14, -1):
        end = places[count - 1] + 1
        if checksums.iban("".join(value[:end].split())):
            return end
    length = _IBAN_LENGTHS.get(value[:2])
    if length and len(places) >= length:
        end = places[length - 1] + 1
        if sum(char.isdigit() for char in value[:end]) >= length - 8:
            return end
    return None


def _card_end(value: str) -> int | None:
    places = [index for index, char in enumerate(value) if char.isdigit()]
    digits = "".join(value[index] for index in places)
    if len(set(digits)) < 2:
        return None
    for count in (len(digits), 16, 15, 14, 13):
        if 13 <= count <= min(19, len(digits)) and checksums.luhn(digits[:count]):
            return places[count - 1] + 1
    return None


def _is_host_address(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    netmask = value.startswith("255.")
    return not (address.is_loopback or address.is_unspecified or address.is_multicast or netmask)


def _german_tax(value: str) -> bool:
    # One in ten numbers passes the check digit by chance. The rule that one digit
    # stands twice or three times, and at least one is absent, removes most of them.
    number = checksums.digits_of(value)
    counts = sorted((number[:10].count(d) for d in set(number[:10])), reverse=True)
    return checksums.german_tax_id(number) and counts[0] in (2, 3) and counts[1] == 1


def _french_social(value: str) -> bool:
    return checksums.french_social_number(value.replace(" ", ""))


def _spanish(value: str) -> bool:
    return checksums.spanish_id(re.sub(r"[ .-]", "", value))
