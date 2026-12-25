"""Each route that changes something leaves an entry in the activity log (ADM-4).

A route says so in its own file, with an option that FastAPI has anyway:

    @router.post("/versions/{id}/freeze", openapi_extra={"x-audit": ["datasets.version_frozen"]})

And one that changes nothing says why, for example a preview or a search with a long body:

    @router.post("/rules/preview", openapi_extra={"x-audit": "Changes nothing: a preview."})

`tests/test_routes.py` lists all routes of the app and fails when one says nothing, or names an
action that its module never records.
"""

from __future__ import annotations

import ast
import tomllib
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from nx_engine.contracts.security import ACTION_PATTERN

MARK = "x-audit"
CHANGING = frozenset({"post", "put", "patch", "delete"})
SHORTEST_REASON = 10


def leaves(*actions: str) -> dict[str, Any]:
    """For the routes of this module. The others write the plain dict."""
    return {MARK: list(actions)}


def leaves_none(why: str) -> dict[str, Any]:
    return {MARK: why}


def known_routes() -> dict[str, Sequence[str] | str]:
    """The routes from before this rule, by method and whole path."""
    modules = tomllib.loads((Path(__file__).parent / "known_routes.toml").read_text("utf-8"))
    return {
        name.replace(" /", f" /api/v1/{module}/", 1): declared
        for module, routes in modules.items()
        for name, declared in routes.items()
    }


def undeclared(
    paths: Mapping[str, Mapping[str, Any]],
    recorded: Mapping[str, frozenset[str]],
    known: Mapping[str, Sequence[str] | str],
) -> Iterator[str]:
    """What is wrong, one line for each route. `paths` is from the app's OpenAPI description.
    `recorded` has the texts in the code of each module, and `known` the routes that were there
    before this rule."""
    for path, methods in paths.items():
        for method, route in methods.items():
            if method not in CHANGING:
                continue
            name = f"{method.upper()} {path}"
            declared = route.get(MARK, known.get(name))
            module = path.removeprefix("/api/v1/").split("/")[0]
            if problem := _problem(declared, recorded.get(module, frozenset())):
                yield f"{name}: {problem}"


def _problem(declared: Sequence[str] | str | None, texts: frozenset[str]) -> str | None:
    if declared is None:
        return (
            "it does not say which entry it leaves in the activity log. Add "
            f'openapi_extra={{"{MARK}": ["<module>.<action>"]}}, or the reason why it changes nothing.'
        )
    if isinstance(declared, str):
        return None if len(declared.strip()) >= SHORTEST_REASON else "the reason is missing."
    if not declared:
        return "the list of actions is empty."
    for action in declared:
        if not ACTION_PATTERN.fullmatch(action):
            return f"“{action}” is not the name of an action."
        if not _is_recorded(action, texts):
            return f"nothing in the module records “{action}”."
    return None


def _is_recorded(action: str, texts: frozenset[str]) -> bool:
    """The code names the action as one text, or puts it together from two."""
    return any(
        action[:cut] in texts and (cut == len(action) or action[cut:] in texts)
        for cut in range(len(action), 3, -1)
    ) or (action.partition(".")[2] in texts)


def texts_in(folder: Path) -> frozenset[str]:
    """Every text in the code of a module, without its tests and its routes."""
    found: set[str] = set()
    for file in folder.rglob("*.py"):
        if "tests" in file.relative_to(folder).parts or file.name == "api.py":
            continue
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                found.add(node.value)
    return frozenset(found)
