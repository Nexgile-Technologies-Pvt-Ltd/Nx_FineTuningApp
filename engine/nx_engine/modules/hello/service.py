"""What `hello` does."""

from __future__ import annotations

from sqlalchemy import select

from nx_engine.contracts.hello import Greeting, GreetingNotFoundError, Hello, NameMissingError
from nx_engine.core import db
from nx_engine.core.ids import new_id
from nx_engine.core.types import Page, PageRequest, utc_now

from .models import GreetingRow


def create() -> Hello:
    """Return the implementation of this module's contract. The registry calls this once."""
    return HelloService()


class HelloService:
    """Keeps greetings in the workspace."""

    def greet(self, name: str) -> Greeting:
        name = name.strip()
        if not name:
            raise NameMissingError
        row = GreetingRow(id=new_id(), name=name, message=f"Hello, {name}.", created_at=utc_now())
        with db.session() as session:
            session.add(row)
        return _to_greeting(row)

    def get_greeting(self, greeting_id: str) -> Greeting:
        with db.read_session() as session:
            row = session.get(GreetingRow, greeting_id)
        if row is None:
            raise GreetingNotFoundError
        return _to_greeting(row)

    def list_greetings(self, page: PageRequest) -> Page[Greeting]:
        query = select(GreetingRow)
        with db.read_session() as session:
            rows = db.paginate(session, query, page, key=GreetingRow.id, newest_first=True)
        return Page(items=[_to_greeting(row) for row in rows.items], next_cursor=rows.next_cursor)


def _to_greeting(row: GreetingRow) -> Greeting:
    return Greeting(id=row.id, name=row.name, message=row.message, created_at=row.created_at)
