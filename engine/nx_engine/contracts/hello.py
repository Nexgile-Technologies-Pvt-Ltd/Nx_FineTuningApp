"""Contract of `hello`, the example module. Copy this pattern for your own module.

A contract holds frozen data classes, errors and one `Protocol` with the calls. It imports only the standard
library, `nx_engine.core.types` and other contracts.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

from nx_engine.core.errors import InvalidError, NotFoundError
from nx_engine.core.types import Page, PageRequest


@dataclass(frozen=True, slots=True)
class Greeting:
    """One saved greeting."""

    id: str
    name: str
    message: str
    created_at: datetime
    """In UTC."""


class NameMissingError(InvalidError):
    """The name is empty."""

    code = "hello.name_missing"

    def __init__(self) -> None:
        super().__init__("The name is empty.", next_step="Type a name and try again.")


class GreetingNotFoundError(NotFoundError):
    """No greeting has this ID."""

    code = "hello.greeting_not_found"

    def __init__(self) -> None:
        super().__init__(
            "This greeting does not exist.", next_step="Go back to the list and pick another one."
        )


@runtime_checkable
class Hello(Protocol):
    """What `hello` offers the other modules."""

    def greet(self, name: str) -> Greeting:
        """Greet someone and save the greeting. Raises `NameMissingError`."""
        ...

    def get_greeting(self, greeting_id: str) -> Greeting:
        """Return one greeting. Raises `GreetingNotFoundError`."""
        ...

    def list_greetings(self, page: PageRequest) -> Page[Greeting]:
        """Return greetings, newest first."""
        ...
