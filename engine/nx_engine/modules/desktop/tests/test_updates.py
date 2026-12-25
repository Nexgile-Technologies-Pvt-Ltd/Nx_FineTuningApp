"""The files of an update pass the same check as every other connection."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.desktop import (
    UpdateAddressInvalidError,
    UpdateFileMissingError,
    UpdateServerAwayError,
)
from nx_engine.modules.desktop.updates import open_file

Answer = Callable[[httpx.Request], httpx.Response]
CONTENT = bytes(range(256)) * 40
ADDRESS = "https://updates.example.com/app"


def server(request: httpx.Request) -> httpx.Response:
    if request.url.path != "/app/release.json":
        return httpx.Response(404)
    start = request.headers.get("range", "bytes=0-").removeprefix("bytes=").removesuffix("-")
    if start == "0":
        return httpx.Response(200, stream=httpx.ByteStream(CONTENT))
    return httpx.Response(206, stream=httpx.ByteStream(CONTENT[int(start) :]))


def client_for(answer: Answer) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(answer))


def test_a_file_comes_as_it_is() -> None:
    client = client_for(server)
    file = open_file(client, f"{ADDRESS}/", "release.json", 0)
    assert (file.start, b"".join(file.chunks)) == (0, CONTENT)
    assert client.is_closed


def test_it_goes_on_in_the_middle() -> None:
    file = open_file(client_for(server), ADDRESS, "release.json", 1000)
    assert (file.start, b"".join(file.chunks)) == (1000, CONTENT[1000:])


def test_a_server_that_starts_again_is_named() -> None:
    whole = client_for(lambda _: httpx.Response(200, stream=httpx.ByteStream(CONTENT)))
    file = open_file(whole, ADDRESS, "release.json", 1000)
    assert (file.start, b"".join(file.chunks)) == (0, CONTENT)


@pytest.mark.parametrize(
    "address",
    [
        "http://updates.example.com/app",
        "https://",
        "file:///etc",
        "https://user:word@updates.example.com",
        "https://updates.example.com/app?token=1",
        "https://[broken",
        "",
    ],
)
def test_only_a_folder_over_https(address: str) -> None:
    client = client_for(server)
    with pytest.raises(UpdateAddressInvalidError):
        open_file(client, address, "release.json", 0)
    assert client.is_closed


@pytest.mark.parametrize(
    "name", ["../secret", "a/../../b", "/etc/passwd", ".hidden", "a?b=c", "", "ä"]
)
def test_no_name_leads_out_of_the_folder(name: str) -> None:
    asked: list[str] = []

    def note(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(200)

    with pytest.raises(UpdateFileMissingError):
        open_file(client_for(note), ADDRESS, name, 0)
    assert asked == []


def broken(_: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("no route")


@pytest.mark.parametrize("answer", [broken, lambda _: httpx.Response(500)])
def test_a_server_that_is_away(answer: Answer) -> None:
    client = client_for(answer)
    with pytest.raises(UpdateServerAwayError):
        open_file(client, ADDRESS, "release.json", 0)
    assert client.is_closed


def test_a_missing_file_is_not_a_missing_server() -> None:
    with pytest.raises(UpdateFileMissingError):
        open_file(client_for(server), ADDRESS, "other.exe", 0)


def test_nothing_goes_out_before_the_user_allowed_it(client: TestClient) -> None:
    """With the real `security`: the refusal is on the list, and the settings can offer to allow it."""
    answer = client.get(
        "/api/v1/desktop/updates/file", params={"address": ADDRESS, "name": "release.json"}
    )
    assert answer.status_code == 403
    assert answer.json()["code"] == "desktop.update_address_not_allowed"
    found = client.get("/api/v1/security/connections", params={"purpose": "app_update"}).json()
    assert [(one["host"], one["state"]) for one in found["items"]] == [
        ("updates.example.com", "refused")
    ]


def test_the_installed_module_brings_no_table() -> None:
    assert not (Path(__file__).parents[1] / "migrations").exists()
