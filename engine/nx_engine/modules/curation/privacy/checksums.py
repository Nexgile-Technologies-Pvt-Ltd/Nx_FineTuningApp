"""Check digits. They tell a real number from any other row of digits."""

from __future__ import annotations

_DNI_LETTERS = "TRWAGMYFPDXBNJZSQVHLCKE"

_VERHOEFF_MULTIPLY = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
    (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
    (4, 0, 1, 2, 3, 9, 5, 6, 7, 8),
    (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2),
    (7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
    (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
_VERHOEFF_PERMUTE = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
    (9, 4, 5, 3, 1, 2, 6, 8, 7, 0),
    (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5),
    (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)


def digits_of(text: str) -> str:
    return "".join(char for char in text if char in "0123456789")


def luhn(number: str) -> bool:
    """Payment cards."""
    total = 0
    for place, char in enumerate(reversed(number)):
        digit = int(char)
        if place % 2:
            digit = digit * 2 - 9 if digit > 4 else digit * 2
        total += digit
    return total % 10 == 0


def iban(value: str) -> bool:
    """International bank account numbers (ISO 13616), without spaces."""
    moved = (value[4:] + value[:4]).upper()
    if not moved.isascii() or not moved.isalnum():
        return False
    return int("".join(str(int(char, 36)) for char in moved)) % 97 == 1


def aba_routing(number: str) -> bool:
    """US bank routing numbers."""
    weights = (3, 7, 1) * 3
    return (
        len(number) == 9
        and number != "0" * 9
        and sum(int(d) * w for d, w in zip(number, weights, strict=True)) % 10 == 0
    )


def german_tax_id(number: str) -> bool:
    """Steuer-Identifikationsnummer: 11 digits, ISO 7064 MOD 11,10."""
    if len(number) != 11 or number[0] == "0":
        return False
    product = 10
    for char in number[:10]:
        total = (int(char) + product) % 10 or 10
        product = total * 2 % 11
    return (11 - product) % 10 == int(number[10])


def french_social_number(value: str) -> bool:
    """NIR: 13 characters and a key of two digits. Corsica uses 2A and 2B."""
    number = value.upper().replace("2A", "19", 1).replace("2B", "18", 1)
    if len(number) != 15 or not number.isdigit():
        return False
    return 97 - int(number[:13]) % 97 == int(number[13:])


def spanish_id(value: str) -> bool:
    """DNI (8 digits and a letter) and NIE (X, Y or Z, 7 digits and a letter)."""
    value = value.upper()
    body = value[:-1]
    if body[:1] in "XYZ":
        body = str("XYZ".index(body[0])) + body[1:]
    return len(body) == 8 and body.isdigit() and _DNI_LETTERS[int(body) % 23] == value[-1]


def verhoeff(number: str) -> bool:
    """Indian Aadhaar numbers."""
    check = 0
    for place, char in enumerate(reversed(number)):
        check = _VERHOEFF_MULTIPLY[check][_VERHOEFF_PERMUTE[place % 8][int(char)]]
    return check == 0
