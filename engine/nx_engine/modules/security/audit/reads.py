"""Who has looked at documents, training data, test cases and answers (#187, ADM-4: "data reads").

Each route says which right it needs (`identity/rights.py`), and `test_rights.py` makes sure that only routes with
one of the rights in `SHOWS_TEXTS` show such texts. This stands in front of them all. So a new route is in the log
too, and nobody has to think of it. A module that knows more calls `audit.record_read` itself, and then this adds
nothing.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any, Final
from urllib.parse import parse_qs
from uuid import UUID

from starlette.concurrency import run_in_threadpool
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from nx_engine.contracts.security import MAX_DETAIL_LENGTH, Right
from nx_engine.modules.security.audit.service import AuditService, noted_by_the_module
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.identity.rights import API, MARK, need_from, written_down

SHOWS_TEXTS: Final = frozenset({Right.READ_CONTENT, Right.REVIEW, Right.READ_BLIND_TEST})
"""An expert who only judges answers reads the question and the passages too."""
AGAIN: Final = 3600.0
"""(proposed) Seconds in which the same person looks at the same thing, and it is one entry. Screens ask again
by themselves, some of them every few seconds."""
REMEMBERED: Final = 10_000
EVERYTHING: Final = "all"
_WATCHED: Final = "nx.reads"
"""In the scope of a request that already goes through a `Reads`. The core and the gate can both put one there."""

type Look = tuple[str, str, str, str]


@dataclass(frozen=True, slots=True)
class Read:
    route: str
    """As in the description of the API, such as `sources/documents/{document_id}/text`."""
    object_type: str
    object_id: str
    project_id: str | None


class Reads:
    """Plain ASGI. It stands behind the check of who is calling."""

    def __init__(self, app: ASGIApp, *, audit: Callable[[], AuditService]) -> None:
        self._app = app
        self._audit = audit
        self._seen: OrderedDict[Look, float] = OrderedDict()
        self._lock = threading.Lock()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "GET" or _WATCHED in scope:
            await self._app(scope, receive, send)
            return
        scope[_WATCHED] = True

        async def noted(message: Message) -> None:
            """The entry comes before the first byte of the answer."""
            if (
                message["type"] == "http.response.start"
                and 200 <= message["status"] < 300
                and not by_the_module
                and (read := read_of(scope)) is not None
                and self._is_new(read)
            ):
                await run_in_threadpool(self._note, read)
            await send(message)

        with noted_by_the_module() as by_the_module:
            await self._app(scope, receive, noted)

    def _is_new(self, read: Read) -> bool:
        actor, now = who.current(), time.monotonic()
        look = (actor.id or actor.name, read.route, read.object_id, read.project_id or "")
        with self._lock:
            last = self._seen.get(look)
            if last is not None and now - last < AGAIN:
                return False
            self._seen[look] = now
            self._seen.move_to_end(look)
            while len(self._seen) > REMEMBERED:
                self._seen.popitem(last=False)
        return True

    def _note(self, read: Read) -> None:
        self._audit().record_read(
            read.object_type, read.object_id, {"route": read.route}, project_id=read.project_id
        )


def read_of(scope: Scope) -> Read | None:
    """What this request reads. None: nothing that Admins may not see either."""
    route = scope.get("route")
    if (template := _template(scope, getattr(route, "path", None))) is None:
        return None
    said = (getattr(route, "openapi_extra", None) or {}).get(MARK)
    try:
        need = need_from(said or _written_down().get(f"GET {template}"))
    except ValueError:
        return None
    if need.right not in SHOWS_TEXTS:
        return None
    project_id = _project(scope)
    kind, object_id = _object(template, scope["path_params"])
    return Read(
        route=template.removeprefix(API),
        object_type=kind,
        object_id=(object_id or project_id or EVERYTHING)[:MAX_DETAIL_LENGTH],
        project_id=project_id,
    )


def _template(scope: Scope, own: str | None) -> str | None:
    """The route knows only its own part of the path. In front of it is what its routers have added."""
    if own is None:
        return None
    path = scope["path"].split("/")
    own_parts = own.split("/")[1:]
    names = {str(value): f"{{{name}}}" for name, value in scope["path_params"].items()}
    front = [names.get(part, part) for part in path[: len(path) - len(own_parts)]]
    return "/".join([*front, *own_parts])


def _object(template: str, values: dict[str, Any]) -> tuple[str, str | None]:
    """`/documents/{document_id}/pages/{number}` is about the document, and `/chunks/items` about the list."""
    parts = template.removeprefix(API).split("/")
    names = [(at, it[1:-1]) for at, it in enumerate(parts) if it.startswith("{")]
    if not names:
        return "/".join(parts[1:]), None
    at, name = next((it for it in reversed(names) if it[1].endswith("_id")), names[-1])
    kind = name.removesuffix("_id") if name.endswith("_id") else parts[at - 1]
    return kind, str(values.get(name, "")) or None


def _project(scope: Scope) -> str | None:
    asked = parse_qs(scope.get("query_string", b"").decode("latin-1")).get("project_id", [])
    try:
        return str(UUID(scope["path_params"].get("project_id") or asked[0]))
    except (ValueError, IndexError):  # it could be any text, and the log takes none
        return None


@cache
def _written_down() -> Mapping[str, str]:
    return written_down()
