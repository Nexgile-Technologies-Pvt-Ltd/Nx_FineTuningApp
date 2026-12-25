"""The description of the routes that a script may use, made from the routes themselves.

A route that is only for the app itself carries `x-internal` with the reason. It is in no description, and the
door does not let it through.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from typing import Any

from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts
from starlette.routing import compile_path

INTERNAL = "x-internal"
_REFERENCE = "#/components/schemas/"

type Description = Mapping[str, Any]


def for_scripts(app: FastAPI, address: str) -> dict[str, Any]:
    """Return the OpenAPI description of the app for scripts."""
    titles = {"core": "Workspaces, jobs and files"} | {
        it.name: it.title for it in app.state.modules
    }
    return without_internal(app.openapi(), titles, address)


def routes_of(app: FastAPI) -> Description:
    """The part of the description that says which routes there are and what they carry.

    The whole description takes seconds to make, because it describes all the data too. No call may wait for that."""
    paths: dict[str, dict[str, Any]] = {}
    for route in iter_route_contexts(app.routes):
        if isinstance(route.original_route, APIRoute) and route.include_in_schema:
            assert route.path_format is not None
            methods = paths.setdefault(route.path_format, {})
            methods |= {
                name.lower(): dict(route.openapi_extra or {}) for name in route.methods or ()
            }
    return {"paths": paths}


def without_internal(
    description: Description, titles: Mapping[str, str], address: str
) -> dict[str, Any]:
    """Leave out the internal routes, and the data that only those use."""
    paths = {
        path: kept
        for path, methods in description["paths"].items()
        if (kept := {name: about for name, about in methods.items() if INTERNAL not in about})
    }
    parts = description.get("components", {}).get("schemas", {})
    used: dict[str, Any] = {}
    waiting = list(_names_in(paths))
    while waiting:
        name = waiting.pop()
        if name not in used and name in parts:
            used[name] = parts[name]
            waiting.extend(_names_in(parts[name]))
    return {
        **description,
        "info": {
            **description["info"],
            "title": "Nx FineTuningApp",
            "description": "What a script on the same computer can do. Every call needs a key.",
        },
        "servers": [{"url": address}],
        "security": [{"key": []}],
        "tags": [{"name": name, "description": title} for name, title in titles.items()],
        "paths": paths,
        "components": {
            "schemas": dict(sorted(used.items())),
            "securitySchemes": {"key": {"type": "http", "scheme": "bearer"}},
        },
    }


def _names_in(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for name, inside in value.items():
            if name == "$ref" and isinstance(inside, str) and inside.startswith(_REFERENCE):
                yield inside.removeprefix(_REFERENCE)
            elif name == "mapping" and isinstance(inside, dict):
                yield from (str(it).removeprefix(_REFERENCE) for it in inside.values())
            yield from _names_in(inside)
    elif isinstance(value, list):
        for inside in value:
            yield from _names_in(inside)


class InternalRoutes:
    """Says which calls are only for the app itself."""

    def __init__(self, description: Description) -> None:
        self._open: list[tuple[str, re.Pattern[str]]] = []
        self._closed: list[tuple[str, re.Pattern[str], re.Pattern[str]]] = []
        for path, methods in description["paths"].items():
            exact = compile_path(path)[0]
            # A part of a path can also stand for several parts, and the description does not say so. When in
            # doubt, a route stays closed.
            wide = re.compile("^" + re.sub(r"\\{.*?\\}", ".+", re.escape(path)) + "$")
            for method, about in methods.items():
                if INTERNAL in about:
                    self._closed.append((method.upper(), exact, wide))
                else:
                    self._open.append((method.upper(), exact))

    def has(self, method: str, path: str) -> bool:
        mine = [(exact, wide) for name, exact, wide in self._closed if name == method]
        if not any(wide.match(path) for _, wide in mine):
            return False
        if any(exact.match(path) for exact, _ in mine):
            return True
        return not any(name == method and exact.match(path) for name, exact in self._open)
