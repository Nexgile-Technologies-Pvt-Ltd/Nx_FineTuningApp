"""What a script may see and call."""

from __future__ import annotations

from nx_engine.modules.api.limits import Bucket
from nx_engine.modules.api.reference import InternalRoutes, without_internal

REASON = {"x-internal": "only the app itself"}


def uses(name: str) -> dict[str, object]:
    return {"responses": {"200": {"schema": {"$ref": f"#/components/schemas/{name}"}}}}


DESCRIPTION = {
    "openapi": "3.1.0",
    "info": {"title": "Engine", "version": "1"},
    "paths": {
        "/runs": {"get": uses("Run"), "delete": REASON | uses("Secret")},
        "/files/{name}": {"get": uses("File")},
        "/files/setup": {"get": REASON},
        "/inside/{place}": {"get": REASON},
        "/inside/{place}/open": {"get": {}},
    },
    "components": {
        "schemas": {
            "Run": {"properties": {"steps": {"items": {"$ref": "#/components/schemas/Step"}}}},
            "Step": {"properties": {"run": {"$ref": "#/components/schemas/Run"}}},
            "File": {},
            "Secret": {},
        }
    },
}


def test_internal_routes_and_their_data_are_left_out() -> None:
    shown = without_internal(DESCRIPTION, {"core": "Jobs"}, "http://127.0.0.1:17861")
    assert {path: list(methods) for path, methods in shown["paths"].items()} == {
        "/runs": ["get"],
        "/files/{name}": ["get"],
        "/inside/{place}/open": ["get"],
    }
    assert list(shown["components"]["schemas"]) == ["File", "Run", "Step"]
    assert shown["tags"] == [{"name": "core", "description": "Jobs"}]
    assert shown["servers"] == [{"url": "http://127.0.0.1:17861"}]
    assert "Secret" in str(DESCRIPTION), "the description of the engine stays as it is"


def test_internal_calls_are_found() -> None:
    routes = InternalRoutes(DESCRIPTION)
    assert routes.has("DELETE", "/runs")
    assert not routes.has("GET", "/runs")
    assert routes.has("GET", "/files/setup"), "it also looks like `/files/{name}`"
    assert not routes.has("GET", "/files/other")
    assert routes.has("GET", "/inside/a")
    assert routes.has("GET", "/inside/a/b"), "a part can stand for several, so it stays closed"
    assert not routes.has("GET", "/inside/a/open")
    assert not routes.has("GET", "/nowhere")


def test_a_bucket_empties_and_fills_up_again() -> None:
    now = 100.0
    bucket = Bucket(2.0, 3, now=lambda: now)
    assert [bucket.take() for _ in range(4)] == [0, 0, 0, 1]
    now += 0.5
    assert [bucket.take() for _ in range(2)] == [0, 1]
    now += 1000
    assert [bucket.take() for _ in range(4)] == [0, 0, 0, 1]
    slow = Bucket(0.1, 1, now=lambda: now)
    assert [slow.take(), slow.take()] == [0, 10]
