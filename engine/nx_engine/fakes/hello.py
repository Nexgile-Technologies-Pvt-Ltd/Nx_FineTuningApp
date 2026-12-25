"""Stand-in for `hello`. Everything it returns is made up."""

from __future__ import annotations

from nx_engine.contracts.hello import Greeting, GreetingNotFoundError, NameMissingError
from nx_engine.core.ids import new_id
from nx_engine.core.types import Page, PageRequest, utc_now


class FakeHello:
    """Keeps greetings in memory. They are gone when the engine stops.

    The registry finds a stand-in by its name: `Fake` and the name of the contract. It must work without
    arguments.
    """

    def __init__(self) -> None:
        self._greetings: dict[str, Greeting] = {}

    def greet(self, name: str) -> Greeting:
        name = name.strip()
        if not name:
            raise NameMissingError
        message = f"Hello, {name}. (sample data)"
        greeting = Greeting(id=new_id(), name=name, message=message, created_at=utc_now())
        self._greetings[greeting.id] = greeting
        return greeting

    def get_greeting(self, greeting_id: str) -> Greeting:
        if greeting_id not in self._greetings:
            raise GreetingNotFoundError
        return self._greetings[greeting_id]

    def list_greetings(self, page: PageRequest) -> Page[Greeting]:
        ids = sorted(
            (key for key in self._greetings if not page.cursor or key < page.cursor), reverse=True
        )
        items = [self._greetings[key] for key in ids[: page.limit]]
        return Page(items=items, next_cursor=items[-1].id if len(ids) > page.limit else None)
