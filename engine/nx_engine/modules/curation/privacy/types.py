"""The kinds of personal data and secrets, and the records that describe a find."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum


class DataType(StrEnum):
    """What a find is. Customer rules add their own types, named ``custom:<name>``."""

    PERSON = "person"
    EMAIL = "email"
    PHONE = "phone"
    ADDRESS = "address"
    DATE_OF_BIRTH = "date_of_birth"
    ID_NUMBER = "id_number"
    BANK_ACCOUNT = "bank_account"
    PAYMENT_CARD = "payment_card"
    IP_ADDRESS = "ip_address"
    PASSWORD = "password"
    ACCESS_KEY = "access_key"
    PRIVATE_KEY = "private_key"


CUSTOM_PREFIX = "custom:"

#: The name of each type on a screen.
TITLES: Mapping[str, str] = {
    DataType.PERSON: "Names of people",
    DataType.EMAIL: "Email addresses",
    DataType.PHONE: "Phone numbers",
    DataType.ADDRESS: "Street addresses",
    DataType.DATE_OF_BIRTH: "Dates of birth",
    DataType.ID_NUMBER: "Identity, tax and staff numbers",
    DataType.BANK_ACCOUNT: "Bank accounts",
    DataType.PAYMENT_CARD: "Payment cards",
    DataType.IP_ADDRESS: "IP addresses",
    DataType.PASSWORD: "Passwords",
    DataType.ACCESS_KEY: "Keys and access tokens",
    DataType.PRIVATE_KEY: "Private keys",
}

#: These need words of a language, such as "born on" or a list of names. The other
#: types have a form of their own and are found in every language.
LANGUAGE_BOUND = frozenset(
    {
        DataType.PERSON,
        DataType.ADDRESS,
        DataType.DATE_OF_BIRTH,
        DataType.ID_NUMBER,
        DataType.PASSWORD,
    }
)

SECRET_TYPES = frozenset({DataType.PASSWORD, DataType.ACCESS_KEY, DataType.PRIVATE_KEY})


@dataclass(frozen=True, slots=True, order=True)
class Finding:
    """One find, as positions in the original text. It never holds the value itself."""

    start: int
    end: int
    #: A ``DataType`` or ``custom:<name>``.
    type: str
    #: The rule that found it, so that a false hit can be explained.
    rule: str

    def __post_init__(self) -> None:
        if not 0 <= self.start < self.end:
            raise ValueError(f"A find cannot reach from {self.start} to {self.end}.")
