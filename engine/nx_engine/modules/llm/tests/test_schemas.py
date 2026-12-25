"""What services can enforce of a schema, and the check that the app makes itself."""

from __future__ import annotations

from typing import Any

import pytest

from nx_engine.contracts.llm import RequestNotValidError
from nx_engine.modules.llm import schemas

PERSON: dict[str, Any] = {
    "type": "object",
    "properties": {"name": {"type": "string", "minLength": 1}, "age": {"type": "integer"}},
    "required": ["name", "age"],
}


def test_objects_are_closed_for_the_service() -> None:
    assert schemas.exact(PERSON) == {**PERSON, "additionalProperties": False}


def test_limits_move_into_the_description() -> None:
    exact = schemas.exact(PERSON, limits=False)
    assert exact is not None
    assert exact["properties"]["name"] == {"type": "string", "description": "(minLength: 1)"}


def test_optional_fields_count_only_where_the_service_knows_them() -> None:
    schema = {**PERSON, "required": ["name"]}
    assert schemas.exact(schema, all_required=True) is None
    assert schemas.exact(schema) is not None


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "array", "items": {"type": "string"}},
        {"type": "object"},
        {"type": "object", "properties": {}, "required": []},
        {**PERSON, "additionalProperties": True},
        {**PERSON, "allOf": [{"required": ["name"]}]},
        {"type": "object", "properties": {"any": {}}, "required": ["any"]},
        {"type": "object", "properties": {"self": {"$ref": "#"}}, "required": ["self"]},
        {
            "type": "object",
            "properties": {"a": {"$ref": "#/$defs/a"}},
            "required": ["a"],
            "$defs": {
                "a": {"type": "array", "items": {"$ref": "#/$defs/b"}},
                "b": {"type": "array", "items": {"$ref": "#/$defs/a"}},
            },
        },
    ],
)
def test_what_no_service_can_enforce(schema: dict[str, Any]) -> None:
    schemas.check_schema(schema)
    assert schemas.exact(schema) is None


def test_definitions_are_kept() -> None:
    schema = {
        "type": "object",
        "properties": {"who": {"$ref": "#/$defs/person"}, "tag": {"enum": ["a", "b"]}},
        "required": ["who", "tag"],
        "$defs": {"person": PERSON},
    }
    exact = schemas.exact(schema)
    assert exact is not None
    assert exact["$defs"]["person"]["additionalProperties"] is False


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "sentence"},
        {"$ref": "https://example.com/schema.json"},
        {"$ref": "file:///etc/passwd"},
        {"type": "object", "properties": {"a": {"$ref": "#/$defs/missing"}}},
        {"$dynamicRef": "#meta"},
    ],
)
def test_wrong_schemas_and_outside_addresses_are_refused(schema: dict[str, Any]) -> None:
    with pytest.raises(RequestNotValidError) as error:
        schemas.check_schema(schema)
    assert error.value.next_step


@pytest.mark.parametrize(
    "text",
    ['{"name": "Ada", "age": 36}', '```json\n{"name": "Ada", "age": 36}\n```\n'],
)
def test_an_answer_that_fits(text: str) -> None:
    assert schemas.read(text, PERSON) == ({"name": "Ada", "age": 36}, "")


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("Here is the answer: {}", "not valid JSON"),
        ('{"name": "Ada", "age": NaN}', "not valid JSON"),
        ('{"name": "Ada"}', "'age' is a required property"),
        ('{"name": "", "age": "36"}', "$.age"),
    ],
)
def test_an_answer_that_does_not_fit(text: str, problem: str) -> None:
    value, said = schemas.read(text, PERSON)
    assert value is None
    assert problem in said


def test_the_correction_names_the_problem_and_the_schema() -> None:
    said = schemas.correction(PERSON, "It is not valid JSON.")
    assert "It is not valid JSON." in said
    assert '"minLength": 1' in said
