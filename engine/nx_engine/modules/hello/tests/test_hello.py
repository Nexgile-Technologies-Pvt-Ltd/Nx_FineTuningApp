"""Tests of `hello`, for other modules to copy."""

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.hello import GreetingNotFoundError, Hello, NameMissingError
from nx_engine.core.db import Database
from nx_engine.core.ids import new_id
from nx_engine.core.types import PageRequest
from nx_engine.fakes.hello import FakeHello
from nx_engine.modules.hello.service import create


@pytest.fixture(params=["real", "fake"])
def hello(request: pytest.FixtureRequest, workspace: Database) -> Hello:
    """The same tests run against the real module and its stand-in."""
    return create() if request.param == "real" else FakeHello()


def test_greeting_is_saved(hello: Hello) -> None:
    greeting = hello.greet("  Zoë ")
    assert greeting.name == "Zoë"
    assert hello.get_greeting(greeting.id) == greeting


def test_empty_name_is_refused(hello: Hello) -> None:
    with pytest.raises(NameMissingError) as error:
        hello.greet("   ")
    assert error.value.code == "hello.name_missing"


def test_unknown_greeting(hello: Hello) -> None:
    with pytest.raises(GreetingNotFoundError):
        hello.get_greeting(new_id())


def test_list_is_paged_newest_first(hello: Hello) -> None:
    made = [hello.greet(f"Person {n}") for n in range(5)]
    first = hello.list_greetings(PageRequest(limit=3))
    second = hello.list_greetings(PageRequest(limit=3, cursor=first.next_cursor))
    assert [*first.items, *second.items] == made[::-1]
    assert second.next_cursor is None


def test_routes(client: TestClient) -> None:
    created = client.post("/api/v1/hello/greetings", json={"name": "Ada"})
    assert created.status_code == 201
    listed = client.get("/api/v1/hello/greetings").json()
    assert listed == {"items": [created.json()], "next_cursor": None}


def test_error_has_code_and_next_step(client: TestClient) -> None:
    answer = client.post("/api/v1/hello/greetings", json={"name": " "})
    assert answer.status_code == 422
    assert answer.headers["content-type"] == "application/problem+json"
    assert answer.json()["code"] == "hello.name_missing"
    assert answer.json()["next_step"]
