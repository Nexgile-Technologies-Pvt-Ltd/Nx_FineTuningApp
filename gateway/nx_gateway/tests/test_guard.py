"""Somebody tries many keys, and no key shows up in a log or an error."""

from __future__ import annotations

import asyncio
import io
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import perf_counter
from typing import Any

import httpx2
import pytest

from nx_gateway.errors import GatewayError
from nx_gateway.guard import FREE_TRIES, MOST_WAITING, Guard
from nx_gateway.masking import Masker, MaskingFormatter
from nx_gateway.public import PublicApp

from .conftest import KEY, SERVICE_KEY, Gateway, digest, free_port, request, target, until
from .standin import StandIn
from .test_process import FOLDER, Process, bundle, start

__all__ = ["start"]

pytestmark = pytest.mark.anyio

#: As the app makes them: "nx-" and 43 characters. Made up for these tests.
REAL_KEY = "nx-SAMPLEkeyForTests_0123456789-abcdefghijWXYZ"
WRONG = {"authorization": "Bearer nx-a-wrong-sample-key"}


class Heard:
    def __init__(self) -> None:
        self.notices: list[dict[str, Any]] = []
        self.time = 1_000.0
        self.guard = Guard(self.notices.append, now=lambda: self.time, second=0.001)

    async def try_keys(self, count: int, address: str = "192.0.2.7") -> list[float]:
        """How long each answer had to wait, in seconds of the guard."""
        waits = []
        for _ in range(count):
            wait = self.guard._count(address, "agent-1")
            waits.append(wait)
        return waits


async def test_the_answers_get_slower_and_slower() -> None:
    heard = Heard()
    assert await heard.try_keys(FREE_TRIES) == [0.0] * FREE_TRIES
    assert heard.notices == []
    assert await heard.try_keys(12) == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 10, 10]
    # Another computer has not tried anything yet.
    assert await heard.try_keys(1, "192.0.2.8") == [0.0]
    heard.time += 61
    assert await heard.try_keys(1) == [0.0]
    heard.guard.close()


async def test_one_notice_at_once_and_then_one_in_a_minute() -> None:
    heard = Heard()
    await heard.try_keys(FREE_TRIES + 6)
    (first,) = heard.notices
    assert (first["code"], first["tries"]) == ("router.many_wrong_keys", FREE_TRIES + 1)
    assert (first["address"], first["agent_id"]) == ("192.0.2.7", "agent-1")
    assert datetime.fromisoformat(first["from"]) <= datetime.fromisoformat(first["to"])
    # A minute lasts 60 ms in this test. The rest comes also when nobody tries again.
    await until(lambda: len(heard.notices) == 2)
    assert heard.notices[1]["tries"] == 5
    await asyncio.sleep(0.15)
    assert len(heard.notices) == 2
    # When the gateway stops, it tells what it knows.
    await heard.try_keys(3)
    await heard.try_keys(2)
    heard.guard.close()
    assert sum(n["tries"] for n in heard.notices) == FREE_TRIES + 11


async def test_single_mistakes_are_no_attack() -> None:
    heard = Heard()
    for _ in range(50):
        assert await heard.try_keys(1) == [0.0]
        heard.time += 61
    heard.guard.close()
    assert heard.notices == []


async def test_only_so_many_answers_wait_at_the_same_time() -> None:
    notices: list[dict[str, Any]] = []
    guard = Guard(notices.append, second=0.05)
    count = FREE_TRIES + MOST_WAITING + 20
    done = await asyncio.gather(
        *(guard.wrong_key("192.0.2.7", None) for _ in range(count)), return_exceptions=True
    )
    guard.close()
    refused = [error for error in done if error is not None]
    assert len(refused) == 20
    for error in refused:
        assert isinstance(error, GatewayError)
        assert (error.status, error.headers["retry-after"]) == (429, "10")
    assert sum(n["tries"] for n in notices) == count


async def test_a_right_key_passes_at_once_while_somebody_guesses(gateway: Gateway) -> None:
    gateway.runtime.guard = Guard(gateway.runtime.log.notice, second=0.2)

    async def guess(path: str) -> httpx2.Response:
        if path.endswith("models"):
            return await gateway.http.get(path, headers=WRONG)
        return await gateway.http.post(path, json=request(), headers=WRONG)

    paths = [gateway.path, "/agents/claims/v1/models", "/agents/nobody/v1/chat/completions"]
    begin = perf_counter()
    guesses = [asyncio.create_task(guess(paths[i % 3])) for i in range(FREE_TRIES + 6)]
    await until(lambda: gateway.runtime.guard._waiting == 6)
    asked = perf_counter()
    assert (await gateway.ask()).status_code == 200
    assert perf_counter() - asked < 0.2
    answers = await asyncio.gather(*guesses)
    assert perf_counter() - begin > 6 * 0.2
    # Every wrong key gets the same words, so that nobody finds out which agents exist.
    assert {a.status_code for a in answers} == {401}
    assert len({a.content for a in answers}) == 1
    entries = await gateway.entries(2)
    notices = [entry["notice"] for entry in entries if "notice" in entry]
    assert [n["address"] for n in notices] == ["127.0.0.1"]
    assert "nx-a-wrong" not in json.dumps(entries)
    gateway.runtime.guard.close()


async def test_a_request_without_a_key_does_not_count(gateway: Gateway) -> None:
    for _ in range(FREE_TRIES + 5):
        answer = await gateway.http.post(gateway.path, headers={"authorization": ""})
        assert answer.status_code == 401
    assert gateway.runtime.log.waiting == 0


async def test_the_notice_names_the_agent_with_the_old_key(gateway: Gateway) -> None:
    gateway.runtime.guard = Guard(gateway.runtime.log.notice, second=0.001)
    ended = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    gateway.document["keys"][0]["expires_at"] = ended
    gateway.apply()
    for _ in range(FREE_TRIES + 1):
        assert (await gateway.ask()).status_code == 401
    (entry,) = await gateway.entries(1)
    assert entry["notice"]["agent_id"] == "agent-1"
    gateway.runtime.guard.close()


# Other computers


@pytest.mark.parametrize("address", ["192.0.2.7", "", "not an address"])
async def test_another_computer_is_refused_while_the_access_is_off(
    gateway: Gateway, address: str
) -> None:
    sent: list[dict[str, Any]] = []

    async def send(message: Any) -> None:
        sent.append(message)

    async def receive() -> Any:
        return {"type": "http.request", "body": json.dumps(request()).encode()}

    async def ask() -> tuple[int, str]:
        sent.clear()
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/agents/claims/v1/models",
            "client": (address, 50_000),
            "headers": [
                (b"host", b"127.0.0.1"),
                (b"authorization", f"Bearer {KEY}".encode()),
            ],
        }
        await PublicApp(gateway.runtime)(scope, receive, send)
        return sent[0]["status"], sent[1]["body"].decode()

    status, body = await ask()
    assert status == 403
    assert json.loads(body)["error"]["code"] == "router.network_access_off"
    gateway.change(listen={"port": gateway.port, "network_access": True})
    assert (await ask())[0] == 200


# Keys in words


def test_a_key_is_masked_and_ordinary_words_stay() -> None:
    masker = Masker()
    masker.know([SERVICE_KEY, "none", 'with"quote-0123'])
    assert masker.text(f"key {REAL_KEY}, {SERVICE_KEY}.") == "key nx-•••WXYZ, •••."
    assert masker.text("There is none for nx-gateway.") == "There is none for nx-gateway."
    assert masker.text(json.dumps({"a": 'with"quote-0123'})) == '{"a": "•••"}'


async def test_the_words_of_a_model_hold_no_key(gateway: Gateway, standin: StandIn) -> None:
    gateway.change_target(secret="sample/service")
    standin.plan.status = 400
    words = f"Bad header: Bearer {SERVICE_KEY}, user {REAL_KEY}"
    standin.plan.error_body = json.dumps({"error": {"message": words}}).encode()
    answer = await gateway.ask()
    assert answer.status_code == 400
    assert answer.json()["error"]["message"] == "Bad header: Bearer •••, user nx-•••WXYZ"


def test_the_log_of_the_gateway_masks_also_a_traceback() -> None:
    masker = Masker()
    masker.know([SERVICE_KEY])
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(MaskingFormatter(masker))
    log = logging.getLogger("sample")
    log.addHandler(handler)
    log.propagate = False
    try:
        raise ValueError(f"Illegal header value b'Bearer {SERVICE_KEY}'")
    except ValueError:
        log.exception("Sample with %s", REAL_KEY)
    finally:
        log.removeHandler(handler)
        log.propagate = True
    text = stream.getvalue()
    assert "Illegal header value b'Bearer •••'" in text
    assert "Sample with nx-•••WXYZ" in text


async def test_no_key_in_any_file_of_the_gateway(
    start: Callable[[], Process], tmp_path: Path, model: tuple[StandIn, str]
) -> None:
    """Search every file, every entry and all that the process prints."""
    gateway, port = start(), free_port()
    # No header can hold this key, and the error of the library names it.
    bad = "sample-service-key\nwith-a-line-break"
    document = bundle(
        port,
        targets=[target("target-1", model[1], secret="sample/service")],
        keys=[{"id": "key-1", "agent_id": "agent-1", "digest": digest(REAL_KEY)}],
    )

    def put(secret: str) -> None:
        document["secrets"] = {"sample/service": secret}
        assert gateway.control.put("/control/settings", json=document).status_code == 200

    put(SERVICE_KEY)
    await asyncio.to_thread(gateway.until, "running")
    url = f"http://127.0.0.1:{port}/agents/claims/v1/chat/completions"
    right = {"authorization": f"Bearer {REAL_KEY}"}
    # Agents put their key into the wrong places, too.
    names = ["x-nx-task", "x-nx-data-class", "x-nx-region", "x-nx-user-group", "x-nx-user"]
    everywhere = right | dict.fromkeys([*names, "x-nx-conversation", "x-nx-time-limit"], REAL_KEY)
    answers = []
    async with httpx2.AsyncClient(trust_env=False, timeout=20) as client:
        body = request(user=REAL_KEY)
        answers.append(await client.post(url, json=body, headers=right))
        answers.append(await client.post(url, json=body, headers=everywhere))
        del everywhere["x-nx-time-limit"]
        answers.append(await client.post(url, json=body, headers=everywhere))
        answers.append(await client.post(url, json=body | {"model": REAL_KEY}, headers=right))
        for path in (REAL_KEY, f"agents/{REAL_KEY}/v1/models", f"agents/claims/v1/{REAL_KEY}"):
            answers.append(await client.get(f"http://127.0.0.1:{port}/{path}", headers=right))
        model[0].plan.status = 401
        answers.append(await client.post(url, json=body, headers=right))
        put(bad)
        answers.append(await client.post(url, json=body, headers=right))
    assert answers[0].status_code == 200
    assert answers[-1].status_code >= 500

    entries = gateway.control.get("/control/entries").text
    assert json.loads(entries)["last"] >= 5
    status = gateway.control.get("/control/status").text
    found = {"entries": entries, "status": status}
    found |= {f"answer {i}": a.text + str(a.headers) for i, a in enumerate(answers)}
    gateway.control.post("/control/stop", json={"drain_seconds": 0})
    pipe = gateway.process.stderr
    assert pipe is not None
    found["printed"] = await asyncio.to_thread(pipe.read)
    for file in (tmp_path / FOLDER).rglob("*"):
        if file.is_file():
            found[file.name] = file.read_bytes().decode()
    assert "settings.json" in found
    for place, text in found.items():
        for key in (REAL_KEY, SERVICE_KEY, "with-a-line-break"):
            assert key not in text, place
