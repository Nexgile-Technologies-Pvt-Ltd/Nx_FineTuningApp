"""The routes for the live version of a model line, with the whole service behind them."""

from __future__ import annotations

from typing import Any

from nx_engine.contracts.serving import Purpose

from .support import eventually
from .test_chats import Desk
from .test_chats import desk as desk  # A fixture.


def ended(desk: Desk, asked: Any) -> Any:
    def look() -> Any:
        return desk.call("GET", f"/switches/{asked['id']}")

    eventually(lambda: look()["ended_at"] is not None, 30)
    return look()


def test_switch_look_go_back_and_take_down(desk: Desk) -> None:
    first, second, third = (desk.version(f"I am v{n}") for n in (1, 2, 3))
    line = first.line_id
    for version in (first, second):
        desk.versions.allow(version.id)

    detail = desk.call("GET", f"/lines/{line}")
    assert (detail["live"], detail["way_back"], detail["last_switch"]) == (None, None, None)
    choices = {one["name"]: one for one in detail["choices"]}
    assert choices["v3"]["blocked_reason"]
    assert choices["v3"]["next_step"]
    assert choices["v1"]["blocked_reason"] is None

    refused = desk.call("POST", f"/lines/{line}/switch", 409, json={"version_id": third.id})
    assert refused["code"] == "serving.not_released"
    refused = desk.call("POST", f"/lines/{line}/rollback", 409, json={})
    assert refused["code"] == "serving.no_rollback"

    for version in (first, second):
        body = {"version_id": version.id, "reason": "A test"}
        asked = desk.call("POST", f"/lines/{line}/switch", 202, json=body)
        assert ended(desk, asked)["state"] == "done"

    shown = next(one for one in desk.call("GET", "/lines")["items"] if one["line_id"] == line)
    assert (shown["live"]["name"], shown["live"]["state"]) == ("v2", "ready")
    assert shown["way_back"]["name"] == "v1"
    assert shown["way_back"]["ready_until"]
    assert shown["last_switch"]["from_name"] == "v1"
    server = desk.call("GET", f"/servers/{shown['live']['server_id']}")
    assert (server["purpose"], server["is_test"]) == (Purpose.PRODUCTION, False)
    refused = desk.call("POST", f"/servers/{server['id']}/stop", 409)
    assert "answers real users" in refused["detail"]

    back = desk.call("POST", f"/lines/{line}/rollback", 202, json={"reason": "Worse"})
    assert back["is_rollback"]
    assert ended(desk, back)["state"] == "done"
    desk.call("POST", f"/lines/{line}/take-down", 204, json={})
    detail = desk.call("GET", f"/lines/{line}")
    assert detail["live"] is None
    assert detail["way_back"]["name"] == "v1"
    assert [one["to_name"] for one in detail["switches"]] == ["v1", "v2", "v1"]


def test_an_unknown_switch(desk: Desk) -> None:
    unknown = "01900000-0000-7000-8000-000000000001"
    assert desk.call("GET", f"/switches/{unknown}", 404)["code"] == "serving.switch_not_found"
