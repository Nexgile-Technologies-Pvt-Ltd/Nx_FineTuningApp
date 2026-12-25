"""Writes `nx_finetuning/types.py`: what the app takes and gives, as types for an editor and for mypy.

    uv run python sdk/tools/make_types.py

It takes the description of the routes from the engine in this repository, and only the types that
the routes in `groups.py` and `client.py` need. `sdk/tests/test_types.py` says when it has to run again.
"""

from __future__ import annotations

import json
import keyword
import re
import subprocess
import sys
import textwrap
from collections.abc import Iterator
from pathlib import Path
from typing import Any

PACKAGE = Path(__file__).parents[1] / "nx_finetuning"
FILE = PACKAGE / "types.py"
Schema = dict[str, Any]

_CALL = re.compile(r'\b_?call\(\s*"(GET|POST|PUT|PATCH|DELETE)",\s*f?"(/[^"]*)"')
_READ = re.compile(r'\b(?:_?pages|_?wait|_filled|ask_patiently)\(\s*f?"(/[^"]*)"')
_IN_BRACES = re.compile(r"\{[^}]*\}")

HEAD = '''"""What the app takes and gives. Made by `tools/make_types.py`, so do not change it by hand.

An answer is a plain `dict`. These types only tell an editor and mypy what is in it. A newer app may
send more. Times are texts in UTC, and large numbers, such as amounts in millionths, are texts of digits.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, TypedDict

if TYPE_CHECKING:
    from typing import NotRequired, TypeAlias

'''


def used_routes() -> set[tuple[str, str]]:
    """Every route that the package calls, with `{}` for an ID."""
    found: set[tuple[str, str]] = set()
    for file in sorted(PACKAGE.glob("*.py")):
        text = file.read_text("utf-8")
        found.update((method, path) for method, path in _CALL.findall(text))
        found.update(("GET", path) for path in _READ.findall(text))
    return {(method, _IN_BRACES.sub("{}", path)) for method, path in found}


def routes_of(spec: Schema) -> dict[tuple[str, str], Schema]:
    return {
        (method.upper(), _IN_BRACES.sub("{}", path.removeprefix("/api/v1"))): about
        for path, methods in spec["paths"].items()
        for method, about in methods.items()
        if isinstance(about, dict)
    }


class Writer:
    """Turns the schemas of a description into Python."""

    def __init__(self, spec: Schema) -> None:
        self._schemas: dict[str, Schema] = spec["components"]["schemas"]
        self._sent: set[str] = set()
        roots: set[str] = set()
        routes = routes_of(spec)
        for route in used_routes():
            about = routes[route]
            body = set(_references(about.get("requestBody")))
            self._sent |= self._reachable(body)
            roots |= body.union(_references(about["responses"]))
        needed = {name for name in self._reachable(roots) if not name.startswith("Page_")}
        self.names = _short_names(needed)
        self.sent = {self.names[name] for name in self._sent}
        """What scripts send. All other types are only read."""

    def _reachable(self, roots: set[str]) -> set[str]:
        seen: set[str] = set()
        todo = [name for name in roots if name != "Problem"]
        while todo:
            if (name := todo.pop()) not in seen:
                seen.add(name)
                todo += _references(self._schemas[name])
        return seen

    def text(self) -> str:
        parts = [HEAD]
        for name, short in sorted(self.names.items(), key=lambda pair: pair[1]):
            parts.append(self._declare(short, self._schemas[name], sent=name in self._sent))
        return "\n".join(parts)

    def fields(self) -> dict[str, dict[str, str] | str]:
        """The same as data, so that a test can compare two versions of the app."""
        return {
            short: self._fields(self._schemas[name], sent=name in self._sent)
            if "properties" in self._schemas[name]
            else self.type_of(self._schemas[name])
            for name, short in self.names.items()
        }

    def _declare(self, short: str, schema: Schema, *, sent: bool) -> str:
        if "properties" not in schema:
            kind = self.type_of(schema)
            if kind.startswith("Literal["):
                return f"{short} = {kind}\n"
            return f'{short}: TypeAlias = "{kind}"\n'
        fields = self._fields(schema, sent=sent)
        if bad := [name for name in fields if not name.isidentifier() or keyword.iskeyword(name)]:
            raise SystemExit(f"{short} has names that Python does not take: {bad}")
        lines = [f"class {short}(TypedDict):"]
        if about := schema.get("description"):
            first = " ".join(about.split("\n\n")[0].split()).replace("\\", "\\\\")
            lines.append(
                textwrap.fill(f'"""{first}"""', 96, initial_indent="    ", subsequent_indent="    ")
            )
            lines.append("")
        lines += [f"    {name}: {kind}" for name, kind in fields.items()]
        return "\n".join([*lines, "", ""])

    def _fields(self, schema: Schema, *, sent: bool) -> dict[str, str]:
        """The app sends every field, but it takes a body that leaves some out."""
        needed = schema.get("required", [])
        fields = {}
        for name, about in schema["properties"].items():
            kind = self.type_of(about)
            fields[name] = f"NotRequired[{kind}]" if sent and name not in needed else kind
        return fields

    def type_of(self, about: Schema) -> str:
        if "$ref" in about:
            return self.names[about["$ref"].rpartition("/")[2]]
        if "const" in about:
            return f"Literal[{json.dumps(about['const'])}]"
        if "enum" in about:
            return f"Literal[{', '.join(json.dumps(value) for value in about['enum'])}]"
        if choices := about.get("anyOf") or about.get("oneOf"):
            return " | ".join(dict.fromkeys(self.type_of(choice) for choice in choices))
        if about.get("allOf"):
            [only] = about["allOf"]
            return self.type_of(only)
        match about.get("type"):
            case "array":
                if "prefixItems" in about:
                    return f"list[{' | '.join(dict.fromkeys(map(self.type_of, about['prefixItems'])))}]"
                return f"list[{self.type_of(about.get('items', {}))}]"
            case "object":
                more = about.get("additionalProperties")
                return f"dict[str, {self.type_of(more) if isinstance(more, dict) else 'Any'}]"
            case str(simple):
                return {
                    "string": "str",
                    "integer": "int",
                    "number": "float",
                    "boolean": "bool",
                    "null": "None",
                }[simple]
        return "Any"


def _references(about: Any) -> Iterator[str]:
    if isinstance(about, dict):
        if isinstance(target := about.get("$ref"), str):
            yield target.rpartition("/")[2]
        for value in about.values():
            yield from _references(value)
    elif isinstance(about, list):
        for value in about:
            yield from _references(value)


def _short_names(names: set[str]) -> dict[str, str]:
    """`nx_engine__contracts__training__RunState` is `RunState`, or `TrainingRunState` when there are two."""
    short = {name: _clean(name.rpartition("__")[2], names) for name in names}
    taken = list(short.values())
    for name, last in short.items():
        if taken.count(last) > 1 and "__" in name:
            short[name] = name.split("__")[-2].title().replace("_", "") + last
    if len(set(short.values())) != len(short):
        raise SystemExit("Two types have the same name.")
    return short


def _clean(name: str, names: set[str]) -> str:
    """`X-Input` is only `X`, unless the answer has an `X` of its own."""
    base, _, side = name.partition("-")
    if not side or f"{base}-{'Output' if side == 'Input' else 'Input'}" not in names:
        return base
    return base if side == "Output" else f"{base}Input"


def main() -> None:
    text = Writer(description()).text()
    FILE.write_text(text, "utf-8", newline="\n")
    subprocess.run([sys.executable, "-m", "ruff", "format", "--quiet", str(FILE)], check=True)
    print(f"{FILE.name}: {text.count('(TypedDict)')} types for {len(used_routes())} routes")


def description() -> Schema:
    import tempfile

    from nx_engine.core.api import create_app
    from nx_engine.core.modules import all_modules
    from nx_engine.core.settings import Settings

    names = frozenset(module.name for module in all_modules())
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        settings = Settings(
            data_dir=Path(folder), token="-", allow_fakes=True, enable_modules=names
        )
        return create_app(settings).openapi()


if __name__ == "__main__":
    main()
