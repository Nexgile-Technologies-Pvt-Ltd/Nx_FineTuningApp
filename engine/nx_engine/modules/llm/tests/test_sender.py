"""Waiting, trying again, the limit on parallel calls, and cancels, against a real local server."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

from nx_engine.contracts.llm import CancelToken
from nx_engine.contracts.security import EgressPurpose, EgressRefusedError
from nx_engine.modules.llm.sender import Address, Cancelled, Patience, Sender
from nx_engine.modules.llm.services import OpenAiService
from nx_engine.modules.llm.wire import Answer, HttpCall, Trouble

from .stand_in import QUICK, Reply, StandIn, StreamingEgress, openai_says, refuses

CALL = HttpCall(path="/chat/completions", body={"model": "m", "messages": []})


@pytest.fixture
def sender() -> Iterator[Sender]:
    sender = Sender(StreamingEgress(), QUICK)
    yield sender
    sender.close()


def address_of(server: StandIn, max_parallel: int = 4) -> Address:
    return Address(
        id="sample",
        base_url=server.url,
        key="sample-key",
        service=OpenAiService(),
        max_parallel=max_parallel,
        purpose=EgressPurpose.LOCAL_PROCESS,
    )


def ask(
    sender: Sender,
    server: StandIn,
    *,
    tries: list[Answer] | None = None,
    cancel: CancelToken | None = None,
    silent_seconds: float = 5,
    say: list[str] | None = None,
    max_parallel: int = 4,
) -> Answer:
    return sender.ask(
        address_of(server, max_parallel),
        CALL,
        silent_seconds=silent_seconds,
        cancel=cancel,
        tries=[] if tries is None else tries,
        say=None if say is None else say.append,
    )


def test_a_question_and_its_answer(sender: Sender) -> None:
    with StandIn(openai_says("Hello there")) as server:
        said: list[str] = []
        assert ask(sender, server, say=said).text == "Hello there" == "".join(said)
        assert len(said) > 1
        (request,) = server.requests
        assert request.path == "/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer sample-key"


@pytest.mark.parametrize("status", [429, 500, 503, 529])
def test_a_busy_service_is_asked_again(sender: Sender, status: int) -> None:
    with StandIn(refuses(status), refuses(status), openai_says("Hello")) as server:
        tries: list[Answer] = []
        assert ask(sender, server, tries=tries).text == "Hello"
        assert [answer.accepted for answer in tries] == [False, False, True]


def test_tries_come_to_an_end(sender: Sender) -> None:
    with StandIn(refuses(429)) as server:
        with pytest.raises(Trouble) as error:
            ask(sender, server)
        assert (error.value.code, error.value.http_status) == ("service_busy", 429)
        assert len(server.requests) == QUICK.busy_tries


@pytest.mark.parametrize("status", [400, 401, 404])
def test_errors_that_waiting_does_not_cure(sender: Sender, status: int) -> None:
    with StandIn(refuses(status)) as server:
        with pytest.raises(Trouble):
            ask(sender, server)
        assert len(server.requests) == 1


def test_the_wait_that_the_service_names() -> None:
    sender = Sender(StreamingEgress(), replace(QUICK, most_seconds_asked=1))
    with StandIn(refuses(429, retry_after="0.2"), openai_says("Hello")) as server:
        started = time.monotonic()
        assert ask(sender, server).text == "Hello"
        assert time.monotonic() - started >= 0.2
    with StandIn(refuses(429, retry_after="3600")) as server:
        with pytest.raises(Trouble):  # the caller hears it now, and not in an hour
            ask(sender, server)
        assert len(server.requests) == 1


def test_waits_get_longer_and_differ() -> None:
    patience = Patience()
    trouble = Trouble("service_busy", may_retry=True, is_busy=True)
    waits = [patience.wait(trouble, tried) for tried in range(1, 9)]
    for tried, wait in enumerate(waits, start=1):
        longest = min(30.0, 0.5 * 2 ** (tried - 1))
        assert longest / 2 <= wait <= longest


def test_one_busy_answer_slows_down_all_calls() -> None:
    """The second call waits as well, instead of asking a service that just said no."""
    sender = Sender(StreamingEgress(), QUICK)
    asked: list[float] = []

    def busy_once(_: object) -> Reply:
        asked.append(time.monotonic())
        return refuses(429, retry_after="0.3") if len(asked) == 1 else openai_says("Hello")

    with StandIn(answer=busy_once) as server, ThreadPoolExecutor() as pool:
        first = pool.submit(ask, sender, server)
        while not any(line.closed_until for line in sender._lines.values()):
            time.sleep(0.005)  # until the no has arrived
        assert ask(sender, server).text == "Hello"
        assert first.result().text == "Hello"
    no, *others = asked
    assert len(others) == 2
    assert min(others) - no >= 0.3


def test_no_more_calls_at_the_same_time_than_allowed(sender: Sender) -> None:
    def slowly(_: object) -> Reply:
        time.sleep(0.03)
        return openai_says("Hello")

    with StandIn(answer=slowly) as server, ThreadPoolExecutor(12) as pool:
        answers = list(pool.map(lambda _: ask(sender, server, max_parallel=3).text, range(12)))
        assert answers == ["Hello"] * 12
        assert server.most_open == 3


def test_a_connection_that_breaks_is_tried_again(sender: Sender) -> None:
    whole = openai_says("Hello there")
    broken = Reply(pieces=whole.pieces[:2], cut=True)
    with StandIn(broken, whole) as server:
        tries: list[Answer] = []
        assert ask(sender, server, tries=tries).text == "Hello there"
        assert [answer.accepted for answer in tries] == [True, True]
        assert tries[0].text == "Hello"


def test_an_answer_without_an_end_is_not_taken_for_a_whole_one(sender: Sender) -> None:
    with StandIn(Reply(pieces=openai_says("Hello there").pieces[:3])) as server:
        with pytest.raises(Trouble) as error:
            ask(sender, server)
        assert error.value.code == "connection_lost"


def test_no_second_try_once_a_piece_was_handed_over(sender: Sender) -> None:
    whole = openai_says("Hello there")
    with StandIn(Reply(pieces=whole.pieces[:2], cut=True), whole) as server:
        said: list[str] = []
        with pytest.raises(Trouble):
            ask(sender, server, say=said)
        assert said == ["Hello"]
        assert len(server.requests) == 1


def test_a_silent_service(sender: Sender) -> None:
    with StandIn(Reply(hold_first=True)) as server:
        tries: list[Answer] = []
        with pytest.raises(Trouble) as error:
            ask(sender, server, silent_seconds=0.1, tries=tries)
        assert error.value.code == "service_too_slow"
        assert all(answer.accepted for answer in tries)  # it may have done the work


def test_nobody_there(sender: Sender) -> None:
    with StandIn(openai_says("")) as server:
        address = address_of(server)
    tries: list[Answer] = []
    with pytest.raises(Trouble) as error:
        sender.ask(address, CALL, silent_seconds=1, cancel=None, tries=tries)
    assert error.value.code == "no_connection"
    assert not any(answer.accepted for answer in tries)


def test_an_answer_that_is_no_json(sender: Sender) -> None:
    with StandIn(Reply(pieces=["data: <html>\n\n"])) as server:
        with pytest.raises(Trouble) as error:
            ask(sender, server)
        assert error.value.code == "answer_not_readable"


@pytest.mark.parametrize(
    "reply",
    [Reply(pieces=openai_says("Hello there").pieces[:3], hold=True), Reply(hold_first=True)],
    ids=["while the answer comes in", "before the first byte"],
)
def test_a_cancel_closes_the_connection_at_once(sender: Sender, reply: Reply) -> None:
    with StandIn(reply) as server:
        cancel = CancelToken()

        def cancel_soon() -> None:
            server.reached.wait(5)
            cancel.cancel()

        threading.Thread(target=cancel_soon).start()
        tries: list[Answer] = []
        started = time.monotonic()
        with pytest.raises(Cancelled):
            ask(sender, server, cancel=cancel, silent_seconds=60, tries=tries)
        assert time.monotonic() - started < 3
        assert server.closed_by_client.wait(3)
        assert tries[0].accepted


def test_a_cancel_ends_a_wait_too() -> None:
    sender = Sender(StreamingEgress(), Patience())
    with StandIn(refuses(429, retry_after="60")) as server:
        cancel = CancelToken()
        threading.Timer(0.2, cancel.cancel).start()
        started = time.monotonic()
        with pytest.raises(Cancelled):
            ask(sender, server, cancel=cancel)
        assert time.monotonic() - started < 3


def test_the_rule_for_outgoing_connections_comes_first(sender: Sender) -> None:
    with StandIn(openai_says("Hello")) as server:
        address = replace(address_of(server), purpose=EgressPurpose.MODEL_CALL)
        with pytest.raises(EgressRefusedError):
            sender.ask(address, CALL, silent_seconds=1, cancel=None, tries=[])
        assert server.requests == []


def test_addresses_beside_the_api() -> None:
    with StandIn(openai_says("")) as server:
        address = address_of(server)
    assert address.url("/chat/completions").endswith("/v1/chat/completions")
    assert address.url("/../tokenize").endswith(f":{server.port}/tokenize")
    assert "sample-key" not in repr(address)
