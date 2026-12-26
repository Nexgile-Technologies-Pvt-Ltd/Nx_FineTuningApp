"""A caller that hangs up too early must not close the door for everybody else."""

import asyncio
import socket
import struct
import sys
import threading
import time
from typing import Any

import pytest
from nx_engine.core import open_doors
from nx_engine.core.open_doors import keep_doors_open, steady

GONE = OSError(22, "The specified network name is no longer available")
HANG_UP = struct.pack("hh", 1, 0)  # SO_LINGER of 0 seconds: the connection ends with a reset


class Listener:
    def __init__(self) -> None:
        self.number = 5

    def fileno(self) -> int:
        return self.number


def test_the_next_caller_is_let_in_after_one_went_away(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(open_doors, "AT_ONCE", 2)
    monkeypatch.setattr(open_doors, "PAUSE", 0.001)
    answers: list[Any] = [GONE, GONE, GONE, "the next caller"]

    async def accept(_proactor: object, _listener: object) -> Any:
        if isinstance(answer := answers.pop(0), OSError):
            raise answer
        return answer

    async def main() -> Any:
        return await steady(accept)(None, Listener())

    assert asyncio.run(main()) == "the next caller"


def test_a_door_that_the_server_closed_stays_closed() -> None:
    listener = Listener()

    async def accept(_proactor: object, _listener: object) -> Any:
        listener.number = -1
        raise GONE

    async def main() -> None:
        with pytest.raises(OSError, match="no longer available"):
            await steady(accept)(None, listener)

    asyncio.run(main())


def test_a_server_that_stops_waits_for_nobody() -> None:
    async def accept(_proactor: object, _listener: object) -> Any:
        await asyncio.Event().wait()

    async def main() -> None:
        waiting = steady(accept)(None, Listener())
        await asyncio.sleep(0)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting

    asyncio.run(main())


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows ends the attempt with an error")
def test_the_door_stays_open_on_windows() -> None:
    keep_doors_open()
    keep_doors_open()  # Each engine of a test asks for it again.
    assert asyncio.run(_a_storm_of_callers()) == b"welcome"


async def _a_storm_of_callers() -> bytes:
    async def welcome(_: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"welcome")
        writer.close()

    server = await asyncio.start_server(welcome, "127.0.0.1", 0)
    address = server.sockets[0].getsockname()
    callers = [threading.Thread(target=_call_and_hang_up, args=(address,)) for _ in range(6)]
    for caller in callers:
        caller.start()
    while any(caller.is_alive() for caller in callers):
        time.sleep(0.01)  # The engine is busy with something else, so that callers have to wait.
        await asyncio.sleep(0.005)
    async with asyncio.timeout(30):
        reader, writer = await asyncio.open_connection(*address)
        said = await reader.read()
    writer.close()
    server.close()
    await server.wait_closed()
    return said


def _call_and_hang_up(address: tuple[str, int]) -> None:
    for number in range(400):
        with socket.socket() as caller:
            caller.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, HANG_UP)
            caller.setblocking(False)
            caller.connect_ex(address)
            time.sleep(0.0005 * (number % 4))
