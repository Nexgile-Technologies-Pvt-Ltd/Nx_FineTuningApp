"""The data types that every contract shares, and what happens to them on the way through the API."""

import logging
from datetime import UTC, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from nx_engine.core.api import create_app
from nx_engine.core.ids import new_id
from nx_engine.core.settings import Settings
from nx_engine.core.types import BigInt, ContractModel, Id, Money, UtcDatetime
from nx_engine.testing import BASE_URL
from pydantic import ValidationError

HUGE = 2**63 - 1


class Everything(ContractModel):
    count: BigInt
    text: str
    at: UtcDatetime
    price: Money


@pytest.fixture
def echo(settings: Settings) -> TestClient:
    app = create_app(settings)

    @app.post("/api/v1/test/echo")
    def answer(body: Everything) -> Everything:
        return body

    return TestClient(app, BASE_URL, headers={"Authorization": f"Bearer {settings.token}"})


def body(**changes: object) -> dict[str, object]:
    return {
        "count": str(HUGE),
        "text": "x",
        "at": "2026-03-29T03:30:00+02:00",
        "price": {"amount_micros": str(-HUGE), "currency": "EUR"},
        **changes,
    }


def test_a_very_large_number_and_a_very_long_text_survive_the_round_trip(echo: TestClient) -> None:
    text = "Größe 🙂 \u0000 \r\n" * 400_000
    answer = echo.post("/api/v1/test/echo", json=body(text=text)).json()
    assert answer["count"] == str(HUGE)
    assert answer["price"] == {"amount_micros": str(-HUGE), "currency": "EUR"}
    assert answer["text"] == text


def test_times_travel_as_utc(echo: TestClient) -> None:
    assert echo.post("/api/v1/test/echo", json=body()).json()["at"] == "2026-03-29T01:30:00Z"


@pytest.mark.parametrize(
    "wrong",
    [
        {"at": "2026-03-29T03:30:00"},
        {"count": 1.5},
        {"price": {"amount_micros": 1.0, "currency": "EUR"}},
    ],
    ids=["time without a zone", "decimal", "decimal money"],
)
def test_a_value_that_would_lose_something_is_refused(
    echo: TestClient, wrong: dict[str, object]
) -> None:
    answer = echo.post("/api/v1/test/echo", json=body(**wrong))
    assert answer.status_code == 422
    assert answer.json()["code"] == "core.invalid_request"


def test_unknown_fields_are_ignored_and_only_their_names_are_logged(
    echo: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG, logger="nx_engine.core.types"):
        answer = echo.post("/api/v1/test/echo", json=body(colour="a customer's secret"))
    assert answer.status_code == 200
    assert "colour" not in answer.json()
    assert "Everything ignored unknown fields: colour" in caplog.text
    assert "a customer's secret" not in caplog.text


def test_ids_sort_by_the_time_they_were_made() -> None:
    ids = [new_id() for _ in range(5000)]
    assert ids == sorted(ids)
    assert len(set(ids)) == len(ids)

    class HasId(ContractModel):
        id: Id

    assert HasId(id=ids[0]).id == ids[0]
    with pytest.raises(ValidationError):
        HasId(id="42")


def test_a_time_in_another_zone_is_kept_as_the_same_moment() -> None:
    class HasTime(ContractModel):
        at: UtcDatetime

    there = datetime(2026, 1, 1, 0, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    assert HasTime(at=there).at == there
    assert HasTime(at=there).at.tzinfo is UTC
