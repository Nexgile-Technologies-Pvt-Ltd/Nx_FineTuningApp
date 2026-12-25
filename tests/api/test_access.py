"""Who may call the app through the address for scripts, and that such a call leaves the same traces.

That the gates stop a script too, is in `test_examples.py`: the guide runs into one and asks a person.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from nx_engine.modules.api.reference import routes_of

from .conftest import ROOT, Route
from .live import Engine, door_for_scripts, running

PAGE = Path(__file__).parent / "foreign_page.mjs"
NEW_PROJECT = {"name": "SAMPLE", "business_unit": "Sample unit", "owner_name": "Sample Owner"}


@pytest.fixture(scope="module")
def engine(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Engine]:
    with running(tmp_path_factory.mktemp("engine")) as found:
        yield found


@pytest.fixture(scope="module")
def door(engine: Engine) -> Engine:
    return door_for_scripts(engine)


def ask(engine: Engine, method: str, path: str, **more: Any) -> httpx.Response:
    headers = {"Authorization": f"Bearer {engine.token}"}
    return httpx.request(method, f"{engine.url}/api/v1{path}", headers=headers, timeout=60, **more)


def newest_entries(engine: Engine, count: int) -> list[dict[str, Any]]:
    found = ask(engine, "GET", "/security/activity", params={"limit": count})
    assert found.status_code == 200, found.text
    items: list[dict[str, Any]] = found.json()["items"]
    return items


def test_a_call_leaves_the_same_entry_as_a_click(engine: Engine, door: Engine) -> None:
    left = []
    for who, name in ((engine, "SAMPLE by a click"), (door, "SAMPLE by a script")):
        made = ask(who, "POST", "/projects", json=NEW_PROJECT | {"name": name})
        assert made.status_code == 201, made.text
        entry = newest_entries(engine, 1)[0]
        assert entry["object_id"] == made.json()["id"]
        assert entry["actor_kind"] == "user"
        left.append({part: entry[part] for part in ("action", "category", "object_type", "actor")})
    click, script = left
    who = click.pop("actor")
    assert script.pop("actor") == f"{who}, with the key “SAMPLE script”"
    assert click == script


def test_nothing_that_is_only_for_the_app_itself_is_described(
    door: Engine, routes: list[Route]
) -> None:
    shown = ask(door, "GET", "/openapi.json").json()["paths"]
    internal = [route for route in routes if route.internal]
    assert len(internal) >= 5
    assert not [str(route) for route in internal if route.method in shown.get(route.path, {})]


def test_the_door_knows_each_internal_route_without_the_whole_description(
    whole_app: FastAPI, routes: list[Route]
) -> None:
    """Nobody would notice in a call that a route is missing here: the door would let it through."""
    found = routes_of(whole_app)["paths"]
    carries = {
        (method, path): "x-internal" in about
        for path, methods in found.items()
        for method, about in methods.items()
    }
    assert carries == {(it.method, it.path): it.internal is not None for it in routes}


def test_a_foreign_web_page_gets_nothing(engine: Engine, door: Engine) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("not run: there is no Node on this computer")
    ready = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")) / "chromium"
    env = {**os.environ}
    if "NX_CHROMIUM" not in env and ready.is_file():
        env["NX_CHROMIUM"] = str(ready)
    before = ask(engine, "GET", "/projects").json()

    done = subprocess.run(
        [node, str(PAGE), door.url, door.token],
        cwd=ROOT,
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=100,
        check=False,
    )
    if done.returncode == 3:
        pytest.skip(f"not run: no test browser, `uv run nx e2e` loads one. {done.stderr[:200]}")
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout)

    blocked = {"blocked": "TypeError"}
    assert got["foreign"] == {
        "read": blocked,
        "read with a key": blocked,
        "write": blocked,
        "write without asking": {"type": "opaque", "status": 0, "code": None},
        "live events": "refused",
    }
    assert got["form"] == {"status": 403, "code": "api.web_page_refused"}
    refused = {"type": "basic", "status": 403, "code": "api.wrong_address"}
    assert got["rebound_page"] == {"status": 403, "code": "api.wrong_address"}
    assert got["rebound"] == {
        "read": refused,
        "read with a key": refused,
        "write": refused,
        "write without asking": refused,
        "live events": "refused",
    }

    assert ask(engine, "GET", "/projects").json() == before, "a page has changed something"
    seen = {
        entry["details"]["reason"]: entry["details"]["web_page"]
        for entry in newest_entries(engine, 50)
        if entry["action"] == "api.call_refused"
    }
    assert seen["api.web_page_refused"] == got["origin"], "the calls have reached the app"
    assert "api.wrong_address" in seen
