"""Runs in the pod of a run, as its first program.

It connects to the app, because the app has no way to start something in a pod without more
rights than it should have. Over this connection the app sends `servers/helper.py`, and from
then on the pod answers like a GPU server over SSH. When the connection is lost, the worker
goes on and this program connects again.

Kubernetes ends a pod with a signal, for example when an urgent run needs the GPU. This program
then tells the worker to save a checkpoint and stop, also when the app is not there.

It needs only Python 3.9 and its standard library. Nothing here may contain a dollar sign with
a bracket: Kubernetes would replace it.
"""

import glob
import json
import os
import signal
import socket
import ssl
import sys
import time
from typing import Any

FOLDER = os.environ["NX_FOLDER"]
LEAVING = os.path.join(FOLDER, "leaving")
"""The app sees this file in the answers of the helper."""
WAITS = (1, 2, 5, 10, 15)
OVER = 3
"""Never 0: Kubernetes would count the run as done, also when it was only interrupted."""


def leave(number: int, frame: object) -> None:
    """Kubernetes wants the pod to end."""
    if not os.path.exists(LEAVING):
        open(LEAVING, "w").close()
    for session in glob.glob(os.path.join(FOLDER, "runs", "*", "session.json")):
        control = os.path.join(os.path.dirname(session), "control.json")
        if not os.path.exists(control):
            with open(control + ".new", "w") as file:
                json.dump({"command": "pause"}, file)
            os.replace(control + ".new", control)


def connect() -> ssl.SSLSocket:
    host, _, port = os.environ["NX_ENGINE"].rpartition(":")
    # The app has made this certificate itself, and only this one is accepted.
    context = ssl.create_default_context(cadata=os.environ["NX_CERTIFICATE"])
    line = socket.create_connection((host, int(port)), timeout=20)  # egress: in a pod, to the app
    try:
        line.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        for name, value in (("TCP_KEEPIDLE", 15), ("TCP_KEEPINTVL", 5), ("TCP_KEEPCNT", 4)):
            line.setsockopt(socket.IPPROTO_TCP, getattr(socket, name), value)
        return context.wrap_socket(line, server_hostname="nx-engine")
    except BaseException:
        line.close()
        raise


def talk() -> bool:
    """One connection. Returns whether there was one at all."""
    with connect() as line, line.makefile("rb") as requests, line.makefile("wb") as answers:
        who = {name: os.environ["NX_" + name.upper()] for name in ("run", "pod", "token")}
        answers.write(json.dumps(who).encode() + b"\n")
        answers.flush()
        # The app takes the connection when it wants to look after this run.
        line.settimeout(None)
        told = json.loads(requests.readline().decode() or "{}")
        if told.get("do") == "end":
            sys.exit(OVER)
        if told.get("do") != "serve":
            return False
        helper: dict[str, Any] = {"__name__": "nx_helper"}
        exec(compile(requests.read(told["bytes"]), "nx", "exec"), helper)  # noqa: S102
        helper["serve"](requests, answers)
    return True


def main() -> None:
    os.umask(0o077)
    signal.signal(signal.SIGTERM, leave)
    tries = 0
    while True:
        try:
            tries = 0 if talk() else tries + 1
        except (OSError, ValueError, KeyError) as error:
            tries += 1
            print("nx-agent: no connection to the app:", type(error).__name__, error, flush=True)  # noqa: T201
        time.sleep(WAITS[min(tries, len(WAITS) - 1)])


if __name__ == "__main__":
    main()
