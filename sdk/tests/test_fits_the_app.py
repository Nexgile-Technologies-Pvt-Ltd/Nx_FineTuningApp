"""Does this package fit the app in the same repository? Customers keep a package for a long time, so what
it uses may grow, but it may not go away or change."""

from __future__ import annotations

import ast
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest
import tomllib
from nx_engine import __version__ as app_version

from ..nx_finetuning import __version__, types
from ..nx_finetuning._http import same_release
from ..tools.make_types import FILE, Writer, description, routes_of, used_routes

ASK = "Customers' scripts would break. Keep the old way too, or ask dev18 on #21."


@pytest.fixture(scope="module")
def spec() -> dict[str, Any]:
    return description()


def test_every_route_is_there_for_scripts(spec: dict[str, Any]) -> None:
    routes, used = routes_of(spec), used_routes()
    assert len(used) > 40
    gone = [f"{method} {path}" for method, path in sorted(used) if (method, path) not in routes]
    assert gone == [], ASK
    internal = [route for route in used if "x-internal" in routes[route]]
    assert internal == [], "the app refuses these for a script"


def test_the_types_still_fit(spec: dict[str, Any]) -> None:
    writer, kept = Writer(spec), _kept()
    now = writer.fields()
    assert kept.keys() <= now.keys(), ASK
    changed = [
        text
        for name, old in kept.items()
        for text in _breaks(name, old, now[name], sent=name in writer.sent)
    ]
    assert changed == [], f"{ASK} If it is all right, run: uv run python sdk/tools/make_types.py"


def test_a_change_that_breaks_a_script_is_found() -> None:
    old = {"id": "str", "state": 'Literal["a", "b"]', "note": "NotRequired[str]"}

    def said(new: dict[str, str], *, sent: bool = False) -> list[str]:
        return list(_breaks("X", old, {**old, **new}, sent=sent))

    assert said({}) == said({"state": 'Literal["b", "a", "c"]'}) == []
    assert said({"more": "int"}) == [], "an answer may have more in it"
    assert said({"more": "int"}, sent=True) == ["X.more is needed now"]
    assert said({"more": "NotRequired[int]", "id": "NotRequired[str]"}, sent=True) == []
    assert said({"note": "str"}, sent=True) == ["X.note was NotRequired[str] and is str"]
    assert said({"id": "int"}) == ["X.id was str and is int"]
    assert said({"state": 'Literal["a"]'}) == [
        """X.state was Literal["a", "b"] and is Literal["a"]"""
    ]
    assert list(_breaks("X", old, {"id": "str", "note": old["note"]}, sent=False)) == [
        "X.state is gone"
    ]


def test_the_versions_belong_together() -> None:
    project = tomllib.loads(FILE.parents[1].joinpath("pyproject.toml").read_text("utf-8"))
    assert project["project"]["version"] == __version__
    assert same_release(app_version), "change `_version.py` and `pyproject.toml` in sdk/ too"


def _kept() -> dict[str, dict[str, str] | str]:
    """The types in the file, as text."""
    found: dict[str, dict[str, str] | str] = {}
    for node in ast.parse(Path(types.__file__).read_text("utf-8")).body:
        match node:
            case ast.ClassDef(name=name, body=body):
                found[name] = {
                    line.target.id: ast.unparse(line.annotation)
                    for line in body
                    if isinstance(line, ast.AnnAssign) and isinstance(line.target, ast.Name)
                }
            case ast.Assign(targets=[ast.Name(id=name)], value=value):
                found[name] = ast.unparse(value)
            case ast.AnnAssign(target=ast.Name(id=name), value=ast.Constant(value=str(text))):
                found[name] = text
    return found


def _breaks(
    name: str, old: dict[str, str] | str, new: dict[str, str] | str, *, sent: bool
) -> Iterable[str]:
    """What a script would notice. `sent` means that scripts send this, and do not only read it."""
    if isinstance(old, str) or isinstance(new, str):
        if not _fits(str(old), str(new)):
            yield f"{name} was {old} and is {new}"
        return
    for field, kind in old.items():
        if field not in new:
            yield f"{name}.{field} is gone"
        elif not _fits(kind, new[field]) and not (sent and new[field] == f"NotRequired[{kind}]"):
            yield f"{name}.{field} was {kind} and is {new[field]}"
    if sent:
        for field in new.keys() - old.keys():
            if not new[field].startswith("NotRequired["):
                yield f"{name}.{field} is needed now"


def _fits(old: str, new: str) -> bool:
    """A list of words may get longer. Everything else stays."""
    before, after = _words(old), _words(new)
    if before is None or after is None:
        return ast.unparse(ast.parse(old)) == ast.unparse(ast.parse(new))
    return before <= after


def _words(kind: str) -> set[str] | None:
    parsed = ast.parse(kind, mode="eval").body
    if not isinstance(parsed, ast.Subscript) or ast.unparse(parsed.value) != "Literal":
        return None
    return {ast.unparse(one) for one in getattr(parsed.slice, "elts", [parsed.slice])}
