"""The routes for the readers, through HTTP on a real workspace, with a small server that answers
as Tika does."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.modules.sources.tests.test_api import BASE, PROJECT, connect, wait_for

PAGE = "<h1>Rules</h1><p>Made-up text in a table.</p><table><tr><td>1</td><td>20</td></tr></table>"


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        self.files: list[bytes] = []
        super().__init__(("127.0.0.1", 0), Handler)

    @property
    def address(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


class Handler(BaseHTTPRequestHandler):
    server: Server

    def do_GET(self) -> None:
        self._say(b"Apache Tika 4.3.0")

    def do_PUT(self) -> None:
        self.server.files.append(self.rfile.read(int(self.headers["content-length"])))
        page = f"<html><body>{PAGE}</body></html>"
        self._say(json.dumps([{"tk:content": page}]).encode())

    def _say(self, answer: bytes) -> None:
        self.send_response(200)
        self.send_header("content-length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    def log_message(self, *_: object) -> None:
        pass


@pytest.fixture
def server() -> Iterator[Server]:
    with Server() as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server
        server.shutdown()


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    place = tmp_path / "Web pages"
    place.mkdir()
    (place / "rules.html").write_text(PAGE)
    return place


def _reader(client: TestClient, kind: str) -> dict[str, Any]:
    readers = client.get(f"{BASE}/readers").json()["readers"]
    return dict(next(reader for reader in readers if reader["kind"] == kind))


def test_readers_say_what_they_cannot_do(client: TestClient) -> None:
    listed = client.get(f"{BASE}/readers").json()
    assert (listed["usual"], listed["server"]) == ("documents", None)
    assert {reader["kind"] for reader in listed["readers"]} == {"documents", "built_in", "server"}
    built_in, server = _reader(client, "built_in"), _reader(client, "server")
    assert built_in["works_offline"] and built_in["is_ready"] and built_in["gaps"]
    assert built_in["stops_working"] == []
    assert not server["works_offline"] and not server["is_ready"]
    assert any("passage" in line for line in server["stops_working"])


def test_server_reads_a_source_after_a_yes(
    client: TestClient, folder: Path, server: Server
) -> None:
    wanted = {"address": server.address, "is_inside": True}
    refused = client.put(f"{BASE}/readers/server", json=wanted)
    assert refused.status_code == 422
    assert refused.json()["code"] == "sources.reader_server_not_confirmed"
    saved = client.put(f"{BASE}/readers/server", json={**wanted, "confirmed": True})
    assert (saved.status_code, saved.json()["version"]) == (200, "4.3.0"), saved.text
    assert server.files == []

    source_id = connect(client, folder)
    place = f"{BASE}/connections/{source_id}"
    change = {"reading": {"languages": ["en"], "readers": {"web": "server"}}}
    assert client.patch(place, json=change).json()["reading"] == change["reading"]
    # Somebody who only changes the languages does not change the reader.
    other = client.patch(place, json={"reading": {"languages": ["de"]}}).json()
    assert other["reading"] == {"languages": ["de"], "readers": {"web": "server"}}
    client.post(f"{place}/syncs")
    wait_for(client, source_id, "ready", 1)
    assert server.files == [PAGE.encode()]
    [document] = client.get(f"{BASE}/documents", params={"project_id": PROJECT}).json()["items"]
    text = client.get(f"{BASE}/documents/{document['id']}/text").json()
    assert text["parser"] == "Tika server 4.3.0, rules 1"
    assert client.get(f"{BASE}/readers").json()["server"]["source_count"] == 1

    client.patch(place, json={"reading": {"languages": ["en"], "readers": {}}})
    again = client.post(f"{place}/read-again")
    assert (again.status_code, again.json()["document_count"]) == (202, 1)
    assert client.delete(f"{BASE}/readers/server").status_code == 204
    assert client.get(f"{BASE}/readers").json()["server"] is None


def test_compare_two_readers(client: TestClient, folder: Path, server: Server) -> None:
    client.put(f"{BASE}/readers/server", json={"address": server.address, "confirmed": True})
    source_id = connect(client, folder)
    place = f"{BASE}/connections/{source_id}"
    client.patch(place, json={"reading": {"languages": ["en"], "readers": {"web": "built_in"}}})
    client.post(f"{place}/syncs")
    wait_for(client, source_id, "ready", 1)
    [document] = client.get(f"{BASE}/documents", params={"project_id": PROJECT}).json()["items"]
    body = {
        "project_id": PROJECT,
        "document_ids": [document["id"]],
        "readers": ["built_in", "server"],
    }
    started = client.post(f"{BASE}/comparisons", json=body)
    assert started.status_code == 202, started.text
    here = f"{BASE}/comparisons/{started.json()['id']}"
    for _ in range(300):
        found = client.get(here).json()
        if found["state"] == "done":
            break
        time.sleep(0.02)
    [about] = found["documents"]
    assert [side["reader"] for side in about["sides"]] == ["built_in", "server"]
    assert [side["table_count"] for side in about["sides"]] == [1, 1]
    assert about["same_words"] == 1
    texts = client.get(f"{here}/documents/{document['id']}").json()
    assert [text["reader"] for text in texts] == ["built_in", "server"]
    assert all("Made-up text" in text["text"]["text"] for text in texts)
    listed = client.get(f"{BASE}/comparisons", params={"project_id": PROJECT}).json()
    assert [row["id"] for row in listed] == [found["id"]]
    unknown = client.get(f"{here}/documents/{source_id}")
    assert unknown.json()["code"] == "sources.comparison_not_found"
    assert client.get(f"{BASE}/documents/{document['id']}").json()["version"] == 1
