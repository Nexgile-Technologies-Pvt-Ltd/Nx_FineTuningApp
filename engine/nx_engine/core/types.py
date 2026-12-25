"""The data types that every contract and route shares.

| For | Use | On the wire |
| --- | --- | --- |
| IDs | `Id` | text, a time-ordered UUID |
| Times | `UtcDatetime` | ISO 8601 text in UTC, ending in `Z` |
| Money | `Money` | whole micro-units as text, and a currency code |
| Numbers that can pass 2^53 | `BigInt` | text, because JavaScript numbers lose precision there |
| Lists | `Page[T]` with `PageRequest` | `items` and `next_cursor` |
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Annotated, Any

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    StringConstraints,
    WithJsonSchema,
    model_validator,
)

log = logging.getLogger(__name__)

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200


def utc_now() -> datetime:
    """Return the current time in UTC."""
    return datetime.now(UTC)


def _to_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("the time needs a time zone, for example 2026-01-31T09:30:00Z")
    return value.astimezone(UTC)


def _to_iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _parse_big_int(value: Any) -> Any:
    if isinstance(value, float):
        raise ValueError("send a large whole number as text, not as a decimal number")
    return value


Id = Annotated[
    str,
    StringConstraints(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"),
]
"""A time-ordered UUID as lower-case text. Make one with `nx_engine.core.ids.new_id()`."""

UtcDatetime = Annotated[
    datetime,
    AfterValidator(_to_utc),
    PlainSerializer(_to_iso, return_type=str, when_used="json"),
]
"""A moment in time. It always has a time zone and always travels as UTC."""

BigInt = Annotated[
    int,
    BeforeValidator(_parse_big_int),
    PlainSerializer(str, return_type=str, when_used="json"),
    WithJsonSchema({"type": "string", "pattern": r"^-?\d+$", "examples": ["9007199254740993"]}),
]
"""A whole number that may pass 2^53. It travels as text, so a screen never rounds it."""


class ContractModel(BaseModel):
    """Base class for all data that crosses a contract or the API.

    Fields the receiver does not know are ignored, so that an older or newer client keeps working. Their
    names are logged at debug level. Their values are not, because they may hold document text.
    """

    model_config = ConfigDict(extra="ignore", frozen=True, protected_namespaces=())

    @model_validator(mode="before")
    @classmethod
    def _log_unknown_fields(cls, data: Any) -> Any:
        if isinstance(data, dict) and log.isEnabledFor(logging.DEBUG):
            known = set(cls.model_fields)
            known.update(field.alias for field in cls.model_fields.values() if field.alias)
            unknown = sorted(str(key) for key in data if key not in known)
            if unknown:
                log.debug("%s ignored unknown fields: %s", cls.__name__, ", ".join(unknown))
        return data


class Money(ContractModel):
    """An amount in millionths of a currency unit. Never a decimal number."""

    amount_micros: BigInt
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]


class PageRequest(ContractModel):
    """Which part of a list to return."""

    cursor: str | None = None
    limit: int = Field(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE)


class Page[T](ContractModel):
    """One part of a list. `next_cursor` is empty on the last page."""

    items: list[T]
    next_cursor: str | None = None

    @classmethod
    def model_parametrized_name(cls, params: tuple[Any, ...]) -> str:
        """Name `Page[Greeting]` `GreetingPage` in the API description and the TypeScript client."""
        return f"{getattr(params[0], '__name__', 'Item')}Page"
