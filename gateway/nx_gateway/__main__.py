"""Start the gateway: ``python -m nx_gateway``.

The engine writes one line of JSON to the standard input:

    {"token": "<control token>", "folder": "<where the gateway keeps its settings>"}

On a team server it may add `"certificate": "<a folder with tls.crt and tls.key>"`. Agents then
use HTTPS. The token comes this way because other programs can read the arguments of a process.
The gateway then writes ``gateway.json`` into the folder, with its process ID and the
port of its control door, and prints the same as one line. It keeps running when the
engine stops.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
import sys
from pathlib import Path
from typing import Any

from nx_gateway.certificate import Certificate
from nx_gateway.control import Control
from nx_gateway.conversations import ConversationsFile
from nx_gateway.journal import Journal
from nx_gateway.listener import Listener, make_server, open_socket
from nx_gateway.masking import MaskingFormatter
from nx_gateway.public import PublicApp
from nx_gateway.runtime import Runtime, SettingsFile
from nx_gateway.settings import Bundle, version

STATE_FILE = "gateway.json"
MIN_TOKEN_LENGTH = 32


async def serve(token: str, folder: Path, certificate: Certificate | None = None) -> None:
    runtime = Runtime(token)
    for handler in logging.getLogger().handlers:
        handler.setFormatter(MaskingFormatter(runtime.masker))
    listener = Listener(PublicApp(runtime), certificate)
    file = SettingsFile(folder, token)
    if (settings := file.load()) is not None:
        runtime.apply(Bundle(settings=settings))
        runtime.waits_for_keys = any(target.secret is not None for target in settings.targets)
        listener.want(settings.listen)
    await runtime.log.open(Journal(folder / "log", runtime.log.instance))
    runtime.recover()
    conversations = ConversationsFile(folder)
    runtime.conversations.restore(conversations.load())
    control = Control(runtime, listener, file, token)
    door = open_socket("127.0.0.1", 0)
    port = door.getsockname()[1]
    door_server = make_server(control.app(), graceful_seconds=2)
    door_task = asyncio.create_task(door_server.serve(sockets=[door]))
    listen_task = asyncio.create_task(listener.run())
    saving = asyncio.create_task(conversations.keep_saving(runtime.conversations))
    _stop_on_signals(control.stop)
    state = {"pid": os.getpid(), "control_port": port, "version": version()}
    state_path = folder / STATE_FILE
    _write_whole(state_path, state)
    sys.stdout.write(json.dumps(state) + "\n")
    sys.stdout.flush()

    stopping = asyncio.create_task(control.stop.wait())
    try:
        await asyncio.wait({stopping, listen_task, door_task}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        listen_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await listen_task
        await listener.close(drain_seconds=control.drain_seconds)
        saving.cancel()
        await asyncio.gather(saving, return_exceptions=True)
        await conversations.save_changes(runtime.conversations)
        runtime.guard.close()
        await runtime.log.close()
        door_server.should_exit = True
        await asyncio.gather(door_task, return_exceptions=True)
        stopping.cancel()
        await runtime.close()
        state_path.unlink(missing_ok=True)


def _stop_on_signals(stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        number = getattr(signal, name, None)
        if number is not None:
            signal.signal(number, lambda *_: loop.call_soon_threadsafe(stop.set))


def _write_whole(path: Path, content: dict[str, Any]) -> None:
    temporary = path.with_suffix(".new")
    temporary.write_text(json.dumps(content), encoding="utf-8")
    temporary.replace(path)


def main() -> int:
    logging.basicConfig(level=logging.WARNING)
    try:
        start = json.loads(sys.stdin.readline())
        token, folder = start["token"], Path(start["folder"])
        if not isinstance(token, str) or len(token) < MIN_TOKEN_LENGTH:
            raise ValueError
    except (ValueError, KeyError, TypeError):
        sys.stderr.write(
            "The gateway needs one line of JSON with a token of at least "
            f"{MIN_TOKEN_LENGTH} characters and a folder. The app starts it by itself.\n"
        )
        return 2
    folder.mkdir(parents=True, exist_ok=True)
    certificate = Certificate(Path(given)) if (given := start.get("certificate")) else None
    asyncio.run(serve(token, folder, certificate))
    return 0


if __name__ == "__main__":
    sys.exit(main())
