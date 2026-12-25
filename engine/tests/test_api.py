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


def test_secrets_are_hidden_in_error_texts(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nx_engine.core import web

    monkeypatch.setattr(web, "_mask", str)  # puts the old one back after the test
    web.use_mask(lambda text: text.replace("hunter2", "•••"))
    answer = client.get("/api/v1/hunter2")
    assert "hunter2" not in answer.text
    assert "•••" in answer.json()["detail"]


def test_every_kind_of_refusal_has_a_code_a_sentence_and_a_next_step(client: TestClient) -> None:
    answers = [
        client.get("/api/v1/nothing"),
        client.delete("/api/v1/core/health"),
        client.post("/api/v1/hello/greetings", json={}),
        client.post(
            "/api/v1/hello/greetings", content="{", headers={"content-type": "application/json"}
        ),
        client.get("/api/v1/hello/greetings/0190b5a0-0000-7000-8000-000000000000"),
        client.get("/api/v1/core/health", headers={"Authorization": "Bearer wrong"}),
    ]
    assert [answer.status_code for answer in answers] == [404, 405, 422, 422, 404, 401]
    for answer in answers:
        assert answer.headers["content-type"] == "application/problem+json"
        problem = answer.json()
        assert "." in problem["code"]
        assert problem["detail"].endswith(".")
        assert problem["next_step"].endswith(".")


def test_who_reads_training_content_is_in_the_activity_log(client: TestClient) -> None:
    for _ in range(3):  # A screen asks again and again, and that is one look.
        assert client.get("/api/v1/sources/documents").status_code == 200
    activity = client.get("/api/v1/security/activity").json()["items"]
    reads = [it for it in activity if it["action"] == "data.read"]
    assert [it["details"] for it in reads] == [{"route": "sources/documents"}]
