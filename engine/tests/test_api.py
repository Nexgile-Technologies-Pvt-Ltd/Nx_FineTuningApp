"""Tests of the rules that every route follows."""

import logging

import pytest
from fastapi.testclient import TestClient
from nx_engine.core.api import create_app
from nx_engine.core.settings import Settings
from nx_engine.testing import BASE_URL


def _is_problem(answer, status: int, code: str) -> bool:
    body = answer.json()
    return bool(
        answer.status_code == status
        and answer.headers["content-type"] == "application/problem+json"
        and body["code"] == code
        and body["detail"].endswith(".")
        and body["next_step"].endswith(".")
    )


def test_a_request_without_the_token_is_refused(settings: Settings) -> None:
    with TestClient(create_app(settings), BASE_URL) as stranger:
        assert _is_problem(stranger.get("/api/v1/core/health"), 401, "core.bad_token")
        wrong = {b"Authorization": "Bearer wrong é".encode()}
        assert _is_problem(
            stranger.get("/api/v1/core/health", headers=wrong), 401, "core.bad_token"
        )


def test_another_host_name_is_refused(client: TestClient) -> None:
    answer = client.get("/api/v1/core/health", headers={"Host": "evil.example:8000"})
    assert _is_problem(answer, 401, "core.bad_token")


def test_health(client: TestClient) -> None:
    assert client.get("/api/v1/core/health").json()["status"] == "ok"


def test_unknown_address(client: TestClient) -> None:
    assert _is_problem(client.get("/api/v1/nothing"), 404, "core.route_not_found")
    assert _is_problem(client.delete("/api/v1/core/health"), 405, "core.method_not_allowed")


def test_a_bad_field_is_named_but_its_value_is_not(client: TestClient) -> None:
    secret = "patient record " * 20
    answer = client.post("/api/v1/hello/greetings", json={"name": secret})
    assert _is_problem(answer, 422, "core.invalid_request")
    assert "`name`" in answer.json()["detail"]
    assert "patient record" not in answer.text


def test_a_page_is_never_larger_than_200(client: TestClient) -> None:
    assert _is_problem(client.get("/api/v1/hello/greetings?limit=201"), 422, "core.invalid_request")


def test_a_bad_cursor_is_refused(client: TestClient) -> None:
    assert _is_problem(client.get("/api/v1/hello/greetings?cursor=%%%"), 422, "core.bad_cursor")


def test_an_unexpected_error_hides_its_text(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    app = create_app(settings)

    @app.get("/api/v1/boom")
    def boom() -> None:
        raise RuntimeError("secret text")

    headers = {"Authorization": f"Bearer {settings.token}"}
    with (
        TestClient(app, BASE_URL, headers=headers, raise_server_exceptions=False) as client,
        caplog.at_level(logging.ERROR),
    ):
        answer = client.get("/api/v1/boom")
    assert _is_problem(answer, 500, "core.unexpected_error")
    assert "secret text" not in answer.text
