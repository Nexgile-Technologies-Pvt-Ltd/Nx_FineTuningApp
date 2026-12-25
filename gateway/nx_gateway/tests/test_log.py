"""The log of the gateway: nothing slows down the answer, and a crash costs a moment only."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

import httpx2
import pytest

from nx_gateway import log as log_module
from nx_gateway.ids import Digests, new_id
from nx_gateway.journal import Journal, entry_line
from nx_gateway.log import Entry, EntryLog

from .conftest import KEY, Gateway, free_port, request, target, until
from .standin import StandIn
from .test_process import Process, ask, bundle

pytestmark = pytest.mark.anyio

#: No text with this word may ever reach the disk or the log.
MARKER = "MARKER7Q"


def entry(**values: Any) -> Entry:
    return Entry(id=new_id(), at=datetime.now(UTC), operation="chat/completions", **values)


async def everything(log: EntryLog, instance: str | None = None, after: int = 0) -> dict[str, Any]:
    batch = await log.read(instance=instance, after=after, limit=1000, wait_seconds=0)
    found: dict[str, Any] = json.loads(batch.encode())
    return found


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(log_module, "GROUP_SECONDS", 0.01)
    monkeypatch.setattr(log_module, "RETRY_SECONDS", 0.01)


@pytest.fixture
async def begin(quick: None, tmp_path: Path) -> AsyncIterator[Callable[[], Any]]:
    """Starts logs on the same folder, one after the other."""
    logs: list[EntryLog] = []

    async def start(**options: Any) -> EntryLog:
        log = EntryLog(**options)
        await log.open(Journal(tmp_path / "log", log.instance))
        logs.append(log)
        return log

    yield start
    for log in logs:
        await log.close()


def written(folder: Path) -> bytes:
    return b"".join(path.read_bytes() for path in sorted((folder / "log").iterdir()))


def _has(folder: Path, line: bytes) -> bool:
    return line in written(folder)


async def crash(log: EntryLog) -> None:
    """End without closing, as a killed process does."""
    assert log._writer is not None
    log._writer.cancel()
    await asyncio.gather(log._writer, return_exceptions=True)
    log._writer = None


async def test_after_a_normal_stop_nothing_is_missing(begin: Any) -> None:
    first = await begin()
    first.add(entry(task="one"))
    await first.close()
    second = await begin()
    second.add(entry(task="two"))

    old = await everything(second)
    assert [(e["number"], e["task"]) for e in old["entries"]] == [(1, "one")]
    assert (old["instance"], old["waiting"]) == (first.instance, 1)
    new = await everything(second, first.instance, old["last"])
    assert [(e["number"], e["task"]) for e in new["entries"]] == [(1, "two")]
    assert new["instance"] == second.instance
    assert (await everything(second, second.instance, 1))["entries"] == []


async def test_a_crash_leaves_a_mark(begin: Any, tmp_path: Path) -> None:
    first = await begin()
    first.add(entry(task="one"))
    slow = entry(task="slow")
    first.begin(slow)
    await until(lambda: b"O " in written(tmp_path))
    await crash(first)

    second = await begin()
    old = await everything(second)
    assert [e["task"] for e in old["entries"]] == ["one"]
    slow_again, gap = (await everything(second, first.instance, 1))["entries"]
    # The request that was open is there, and it has no made-up figures.
    assert (slow_again["id"], slow_again["result"]) == (slow.id, "interrupted")
    assert slow_again["error_code"] == "router.gateway_stopped"
    assert slow_again["total_ms"] is None
    assert gap["id"] == first.instance
    assert gap["gap"]["from"] <= gap["gap"]["to"]


async def test_a_line_that_was_cut_off_does_not_count(begin: Any, tmp_path: Path) -> None:
    first = await begin()
    first.add(entry(task="one"))
    await until(lambda: b"E 1 " in written(tmp_path))
    await crash(first)
    path = next((tmp_path / "log").iterdir())
    with path.open("ab") as file:
        file.write(entry_line(2, new_id(), b'{"task":"two"}')[:-8])
    second = await begin()
    assert [e["task"] for e in (await everything(second))["entries"]] == ["one"]


async def test_stored_entries_leave_the_disk(
    begin: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("nx_gateway.journal.MAX_FILE_BYTES", 1)
    log = await begin()
    slow = entry(task="slow")
    log.begin(slow)
    for number in range(1, 4):
        log.add(entry())
        line = b"E %d " % number
        await until(partial(_has, tmp_path, line))
    assert len(list((tmp_path / "log").iterdir())) >= 3
    await everything(log, log.instance, 3)
    await until(lambda: len(list((tmp_path / "log").iterdir())) == 1)
    # The request that is still open is in the last file too.
    assert slow.id.encode() in written(tmp_path)
    # What was stored before it could be written does not need the disk at all.
    log.add(entry(task="gone"))
    await everything(log, log.instance, 4)
    await asyncio.sleep(0.1)
    assert b"gone" not in written(tmp_path)


async def test_the_disk_takes_nothing(
    begin: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = await begin(max_waiting=3)
    write = Journal.write

    def full(*_: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Journal, "write", full)
    for number in range(5):
        log.add(entry(task=str(number)))
    await until(lambda: log.problem is not None)
    assert log.problem == "No space left on device"
    # The newest entries wait in memory up to the limit, and the others are counted.
    found = await everything(log)
    assert [(e["number"], e["task"]) for e in found["entries"]] == [(3, "2"), (4, "3"), (5, "4")]
    assert found["lost"] == 2
    monkeypatch.setattr(Journal, "write", write)
    await until(lambda: log.problem is None)
    assert b"E 5 " in written(tmp_path)


async def test_a_reader_without_a_past_gets_everything(begin: Any) -> None:
    """The workspace came back from an older copy. The same entry can come twice, and the
    engine knows it by its ID."""
    log = await begin()
    log.add(entry())
    for instance in (None, "", new_id()):
        assert len((await everything(log, instance, 7))["entries"]) == 1


async def test_an_answer_does_not_wait_for_the_disk(
    gateway: Gateway, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quick: None
) -> None:
    def slow(*_: Any) -> None:
        time.sleep(0.5)

    monkeypatch.setattr(Journal, "write", slow)
    await gateway.runtime.log.open(Journal(tmp_path / "log", gateway.runtime.log.instance))
    began = time.perf_counter()
    for _ in range(20):
        assert (await gateway.ask()).status_code == 200
    assert time.perf_counter() - began < 2
    await gateway.runtime.log.close()


async def test_people_and_conversations_are_digests(gateway: Gateway) -> None:
    person = f"{MARKER.lower()}@example.org"
    headers = {"x-nx-conversation": f"conversation of {person}"}
    await gateway.ask(user=person)
    await gateway.ask(safety_identifier=person)
    await gateway.http.post(gateway.path, json=request(), headers=headers | {"x-nx-user": person})
    await gateway.ask()
    entries = await gateway.entries(4)
    users = [e["user_digest"] for e in entries]
    assert users[0] == users[1] == users[2] == gateway.runtime.digests.user(person)
    assert users[3] is None
    conversation = entries[2]["conversation_digest"]
    assert conversation == gateway.runtime.digests.conversation(headers["x-nx-conversation"])
    assert MARKER.lower() not in json.dumps(entries)
    # Without the token of this computer, nobody can try out addresses.
    assert Digests("another token").user(person) != users[0]


@pytest.fixture
def start(tmp_path: Path) -> Any:
    running: list[Process] = []

    def begin() -> Process:
        running.append(Process(tmp_path / "gateway"))
        return running[-1]

    yield begin
    for process in running:
        process.close()


async def test_no_text_reaches_the_disk(start: Any, model: tuple[StandIn, str]) -> None:
    """Words of the request in each place where an agent can put them, and in the answer."""
    gateway, port = start(), free_port()
    policy = {
        "version_id": "policy-1",
        "number": 1,
        "tasks": ["triage"],
        "data_classes": ["personal"],
        "regions": ["eu"],
    }
    values = bundle(port, targets=[target("target-1", model[1])], policy=policy)
    await asyncio.to_thread(gateway.control.put, "/control/settings", json=values)
    await asyncio.to_thread(gateway.until, "running")
    names = ("task", "data-class", "region", "user-group", "conversation", "user")
    headers = {f"x-nx-{name}": f"{MARKER}-{name}" for name in names}
    async with httpx2.AsyncClient(
        base_url=f"http://127.0.0.1:{port}/agents/claims/v1",
        headers={"authorization": f"Bearer {KEY}"},
        trust_env=False,
    ) as client:
        for fields in (
            {"stream": False},
            {"stream": True},
            {"model": f"{MARKER}-model", "user": f"{MARKER}-person"},
            {"tools": [{"type": "function", "function": {"name": MARKER}}]},
            {"metadata": {MARKER: MARKER}},
        ):
            words = [{"role": "user", "content": f"{MARKER} question"}]
            for extra in ({}, headers):
                await client.post(
                    "/chat/completions", json=request(messages=words) | fields, headers=extra
                )
        await client.post("/chat/completions", content=f"{MARKER} is not JSON".encode())
        await client.post(f"/{MARKER}", json={MARKER: MARKER})
    found = (await asyncio.to_thread(gateway.control.get, "/control/entries")).json()
    assert len(found["entries"]) == 11
    assert {e["result"] for e in found["entries"]} >= {"answered", "refused"}
    # Each answer of the stand-in model has this word.
    assert "stand-in" not in json.dumps(found)
    assert MARKER not in json.dumps(found)
    await until(lambda: b"E 11 " in written(gateway.folder))
    await asyncio.to_thread(gateway.control.post, "/control/stop", json={"drain_seconds": 0})
    assert await asyncio.to_thread(gateway.process.wait, 10) == 0
    files = [p for p in gateway.folder.rglob("*") if p.is_file()]
    assert files
    for path in files:
        assert MARKER.encode() not in path.read_bytes(), path
        assert b"stand-in" not in path.read_bytes(), path
    assert MARKER not in gateway.process.stderr.read()


async def test_a_killed_gateway_loses_a_second_at_most(start: Any) -> None:
    gateway, port = start(), free_port()

    def work() -> dict[str, Any]:
        gateway.control.put("/control/settings", json=bundle(port))
        gateway.until("running")
        with ThreadPoolExecutor(4) as pool:
            for _ in range(40):
                pool.submit(ask, port)
        time.sleep(1)
        gateway.process.kill()
        gateway.process.wait()
        found: dict[str, Any] = start().control.get("/control/entries").json()
        return found

    found = await asyncio.to_thread(work)
    assert [e["number"] for e in found["entries"]] == list(range(1, 41))
    assert found["waiting"] == 1  # the mark of the gap
