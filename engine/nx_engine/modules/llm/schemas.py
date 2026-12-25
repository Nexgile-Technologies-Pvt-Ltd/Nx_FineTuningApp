"""JSON schemas: what a service can enforce, and the check that this app always makes itself.

Services take only a part of JSON Schema, and each a different part. `exact` gives them what
they can take. The answer is then checked here against the whole schema of the caller.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from typing import Any

import jsonschema
from jsonschema import Draft202012Validator

from nx_engine.contracts.llm import RequestNotValidError

_PLAIN = frozenset({"type", "enum", "const", "description", "title", "$ref"})
_LIMITS = frozenset(
    {
        "minLength", "maxLength", "pattern", "format", "multipleOf", "minimum", "maximum",
        "exclusiveMinimum", "exclusiveMaximum", "minItems", "maxItems",
    }
)  # fmt: skip
_FENCE = re.compile(r"\A\s*```(?:json)?\s*\n(.*)\n\s*```\s*\Z", re.DOTALL)


class _NotPossible(Exception):
    """This schema says something that services cannot enforce."""


def check_schema(schema: Mapping[str, Any]) -> None:
    """Refuse a schema that is itself wrong, before anything is sent.

    A reference may only lead to a place in the same schema. So the check of an answer never
    fetches anything from an address.
    """
    try:
        Draft202012Validator.check_schema(schema)
    except jsonschema.SchemaError as error:
        raise RequestNotValidError(
            f"The JSON schema of this request is not valid: {error.message[:200]}",
            "Correct the schema.",
        ) from None
    for reference in _references(schema):
        if not _leads_somewhere(reference, schema):
            raise RequestNotValidError(
                "The JSON schema of this request refers to a part that it does not have.",
                "Put every part into the schema itself, under “$defs”.",
            )


def _references(node: Any) -> Iterator[Any]:
    if isinstance(node, Mapping):
        yield from (node[word] for word in ("$ref", "$dynamicRef") if word in node)
        for child in node.values():
            yield from _references(child)
    elif isinstance(node, list | tuple):
        for child in node:
            yield from _references(child)


def _leads_somewhere(reference: Any, schema: Mapping[str, Any]) -> bool:
    if reference == "#":
        return True
    if not isinstance(reference, str) or not reference.startswith("#/"):
        return False
    place: Any = schema
    for step in reference[2:].split("/"):
        step = step.replace("~1", "/").replace("~0", "~")
        if not isinstance(place, Mapping) or step not in place:
            return False
        place = place[step]
    return True


def exact(
    schema: Mapping[str, Any], *, all_required: bool = False, limits: bool = True
) -> dict[str, Any] | None:
    """The same schema in the part that services enforce word for word, or None.

    With `all_required`, a schema with an optional field gives None, because OpenAI's strict
    mode knows no optional fields. Without `limits`, limits such as `maximum` move into the
    description, because Claude's API refuses them.
    """
    if schema.get("type") != "object":
        return None
    try:
        return _exact(schema, all_required, limits, path=())
    except _NotPossible:
        return None


def _exact(node: Any, all_required: bool, limits: bool, path: tuple[int, ...]) -> dict[str, Any]:
    if not isinstance(node, Mapping) or not node or id(node) in path:
        raise _NotPossible
    path = (*path, id(node))

    def inner(child: Any) -> dict[str, Any]:
        return _exact(child, all_required, limits, path)

    if "$ref" in node and node["$ref"] == "#":
        raise _NotPossible  # it contains itself
    if any(word in node for word in ("allOf", "not", "if", "patternProperties", "prefixItems")):
        raise _NotPossible
    result: dict[str, Any] = {key: node[key] for key in node if key in _PLAIN}
    told = {key: node[key] for key in node if key in _LIMITS}
    if limits:
        result |= told
    elif told:
        words = ", ".join(f"{key}: {value}" for key, value in told.items())
        result["description"] = f"{result.get('description', '')} ({words})".strip()
    for word in ("$defs", "definitions"):
        if word in node:
            result[word] = {name: inner(child) for name, child in node[word].items()}
            _refuse_loops(result[word])
    for word in ("anyOf", "oneOf"):
        if word in node:
            result["anyOf"] = [inner(child) for child in node[word]]
    kind = node.get("type")
    kinds = kind if isinstance(kind, list) else [kind]
    if "object" in kinds or "properties" in node:
        properties = node.get("properties")
        if not properties or node.get("additionalProperties", False) is not False:
            raise _NotPossible
        required = list(node.get("required", ()))
        if all_required and set(required) != set(properties):
            raise _NotPossible
        result["properties"] = {name: inner(child) for name, child in properties.items()}
        result["required"] = required
        result["additionalProperties"] = False
    if "array" in kinds:
        result["items"] = inner(node.get("items"))
    if not result.keys() & {"type", "enum", "const", "$ref", "anyOf"}:
        raise _NotPossible
    return result


def _refuse_loops(definitions: Mapping[str, Any]) -> None:
    """A definition that leads back to itself cannot be enforced."""
    uses = {
        name: {
            other
            for other in definitions
            if re.search(rf'"#/(?:\$defs|definitions)/{re.escape(other)}"', json.dumps(body))
        }
        for name, body in definitions.items()
    }
    done: set[str] = set()
    while ready := {name for name, others in uses.items() if name not in done and others <= done}:
        done |= ready
    if done != set(definitions):
        raise _NotPossible


def instruction(schema: Mapping[str, Any]) -> str:
    """For services that do not take the schema: say it in the question."""
    return (
        "Answer with one JSON value and nothing else: no introduction, no code fence. "
        f"It has to fit this JSON schema:\n{json.dumps(schema, ensure_ascii=False)}"
    )


def correction(schema: Mapping[str, Any], problem: str) -> str:
    """What to say to the model when its answer did not fit."""
    return f"Your last answer does not fit. {problem}\n\n{instruction(schema)}"


def read(text: str, schema: Mapping[str, Any]) -> tuple[Any, str]:
    """The value in the answer, and what is wrong with it. An empty text means that it fits.

    The text about the problem can repeat the answer. Send it to the model, and never log it.
    """
    if fenced := _FENCE.match(text):
        text = fenced[1]
    try:
        value = json.loads(text, parse_constant=_refuse_constant)
    except ValueError:
        return None, "It is not valid JSON."
    found = Draft202012Validator(schema).iter_errors(value)
    errors = sorted(found, key=lambda error: list(map(str, error.absolute_path)))
    if not errors:
        return value, ""
    said = [f"{error.json_path}: {error.message[:300]}" for error in errors[:5]]
    return None, "\n".join(["These parts are wrong:", *said])


def _refuse_constant(name: str) -> None:
    raise ValueError(f"{name} is not JSON")
