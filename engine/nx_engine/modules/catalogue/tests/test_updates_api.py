"""The routes for newer lists: taking one, the page of changes, decisions and the address."""

from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.catalogue import Catalogue, Purpose
from nx_engine.contracts.projects import Projects
from nx_engine.core import host, registry
from nx_engine.modules.catalogue.updates.signed import DEVELOPMENT_KEY, development_key, sign

from .support import CLAUDE, OPEN, SAMPLE_PROJECT_ID
from .updates_support import CLOSED, ListOf

UPDATES = "/api/v1/catalogue/updates"
OUR_DAY = "2027-01-11"
QWEN = "qwen3.8-27b"


@pytest.fixture
def key_of_this_computer(client: TestClient) -> Iterator[None]:
    """The app trusts a key that was made here, because it runs from the source."""
    place = host.packs_dir().with_name("catalogue-development.key")
    place.parent.mkdir(parents=True, exist_ok=True)
    development_key(place)
    yield
    place.unlink()


def in_json(newer: ListOf) -> dict[str, str]:
    key = development_key(host.packs_dir().with_name("catalogue-development.key"))
    content = sign(json.dumps(newer.data), DEVELOPMENT_KEY, key)
    return {"content_base64": base64.b64encode(content).decode()}


def a_use() -> None:
    """One line asks for Claude as a judge, so that a change of its terms is about this line."""
    line = registry.get(Projects).list_lines(SAMPLE_PROJECT_ID)[0]
    catalogue = registry.get(Catalogue)
    catalogue.licence_check(
        CLAUDE, Purpose.JUDGE_REPORTING, project_id=line.project_id, line_id=line.id
    )
    catalogue.licence_check(OPEN, Purpose.BASE, project_id=line.project_id, line_id=line.id)


def refused(answer: Any, status: int, code: str) -> dict[str, Any]:
    body: dict[str, Any] = answer.json()
    assert (answer.status_code, body["code"]) == (status, code)
    assert body["next_step"]
    return body


def test_a_fresh_app_shows_the_list_that_came_with_it(client: TestClient) -> None:
    page = client.get(UPDATES).json()
    assert page["in_use"]["source"] == "app"
    assert page["in_use"]["released_on"] == "2026-12-25"
    assert (page["changes"], page["open_count"], page["address"]) == ([], 0, None)
    assert len(page["lists"]) == 1


@pytest.mark.usefixtures("key_of_this_computer")
def test_from_the_file_to_the_decision(client: TestClient) -> None:
    a_use()
    newer = ListOf().on(OUR_DAY).licence(OPEN, CLOSED).retires(CLAUDE, "2027-03-01")
    taken = client.post(UPDATES, json=in_json(newer)).json()
    assert (taken["is_new"], taken["change_count"], taken["warning_count"]) == (True, 2, 2)
    assert client.post(UPDATES, json=in_json(newer)).json()["is_new"] is False

    page = client.get(UPDATES).json()
    assert (page["in_use"]["source"], page["open_count"]) == ("file", 2)
    by_kind = {change["kind"]: change for change in page["changes"]}
    terms, day = by_kind["terms"], by_kind["retirement"]
    assert terms["before"]["licences"][0]["name"] == "Apache-2.0"
    assert terms["after"]["licences"][0]["name"] == CLOSED["name"]
    assert (day["before"]["retires_on"], day["after"]["retires_on"]) == (None, "2027-03-01")
    (item,) = terms["items"]
    assert (item["kind"], item["purpose"], item["state"]) == ("line", "base", "open")
    assert (item["before"], item["after"]) == ("allowed", "unknown_terms")
    listed = client.get("/api/v1/catalogue/models", params={"text": "opus"}).json()["items"]
    assert listed[0]["retires_on"] == "2027-03-01"

    decide = f"{UPDATES}/items/{item['id']}"
    refused(client.post(f"{decide}/check"), 409, "catalogue.change_still_open")
    refused(
        client.post(f"{decide}/accept", json={"reason": " "}),
        422,
        "catalogue.change_decision_not_valid",
    )
    replaced = client.post(f"{decide}/replace", json={"replacement_id": QWEN, "reason": ""})
    assert (replaced.json()["state"], replaced.json()["reason"]) == ("replace", None)
    accepted = client.post(f"{decide}/accept", json={"reason": "Our contract covers it."}).json()
    assert (accepted["state"], accepted["replacement_name"]) == ("accepted", None)
    assert client.get(UPDATES).json()["open_count"] == 1
    refused(client.post(f"{UPDATES}/items/nobody/check"), 404, "catalogue.change_item_not_found")


@pytest.mark.usefixtures("key_of_this_computer")
def test_a_file_that_is_no_list(client: TestClient) -> None:
    refused(
        client.post(UPDATES, json={"content_base64": "no base64!"}),
        422,
        "catalogue.update_not_readable",
    )
    changed = in_json(ListOf().on(OUR_DAY))
    text = base64.b64decode(changed["content_base64"]).replace(b"Apache-2.0", b"Apache-9.0")
    refused(
        client.post(UPDATES, json={"content_base64": base64.b64encode(text).decode()}),
        422,
        "catalogue.update_not_trusted",
    )
    assert client.get(UPDATES).json()["in_use"]["source"] == "app"


def test_the_address(client: TestClient) -> None:
    refused(client.post(f"{UPDATES}/look"), 409, "catalogue.update_no_address")
    url = "https://lists.example/models.json"
    saved = client.put(f"{UPDATES}/address", json={"url": url})
    assert saved.json() == {"url": url, "looked_at": None, "problem": None}
    assert client.get(UPDATES).json()["address"]["url"] == url
    assert client.delete(f"{UPDATES}/address").status_code == 204
    assert client.get(UPDATES).json()["address"] is None
    assert client.put(f"{UPDATES}/address", json={"url": "file:///etc"}).status_code == 422
