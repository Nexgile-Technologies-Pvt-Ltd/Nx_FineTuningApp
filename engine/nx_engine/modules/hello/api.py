"""Routes of `hello`. The app adds `/api/v1/hello` in front of each path."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import Field

from nx_engine.contracts.hello import Greeting, Hello
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, Page
from nx_engine.core.web import PageQuery

router = APIRouter()


class NewGreeting(ContractModel):
    """Whom to greet."""

    name: str = Field(max_length=200)


@router.post("/greetings", status_code=201)
def create_greeting(body: NewGreeting) -> Greeting:
    """Greet someone and save the greeting."""
    return registry.get(Hello).greet(body.name)


@router.get("/greetings")
def list_greetings(page: PageQuery) -> Page[Greeting]:
    """List the saved greetings, newest first."""
    return registry.get(Hello).list_greetings(page)


@router.get("/greetings/{greeting_id}")
def get_greeting(greeting_id: Id) -> Greeting:
    """Return one greeting."""
    return registry.get(Hello).get_greeting(greeting_id)
