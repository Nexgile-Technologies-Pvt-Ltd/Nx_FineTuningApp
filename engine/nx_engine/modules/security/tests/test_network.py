"""Nothing leaves the computer during local work (#188, NFR-3).

This runs a real engine under `strace`, with every module switched on. The guard stays out of
the way of the result: `strace` also notes a connection that was tried and refused.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from nx_engine.core.modules import all_modules
from nx_engine.modules.security.tests.network_watch import Contact, Watch, can_watch, read, watched

needs_strace = pytest.mark.skipif(
    not can_watch(), reason="needs Linux with strace, and the right to use it"
)

TOKEN = "token-for-the-network-test"


def clean_environment(**more: str) -> dict[str, str]:
    """Without the proxies of this computer, so that a way out would be seen as what it is."""
    kept = {name: value for name, value in os.environ.items() if not name.lower().endswith("proxy")}
    return {**kept, **more}


@needs_strace
def test_the_watch_sees_what_goes_out() -> None:
    code = """
import socket
for family, address in ((socket.SOCK_STREAM, ("192.0.2.1", 443)), (socket.SOCK_DGRAM, ("192.0.2.2", 9))):
    with socket.socket(socket.AF_INET, family) as one:
        one.settimeout(0.1)
        try:
            one.connect(address)
        except OSError:
            pass
with socket.create_server(("127.0.0.1", 0)) as server:
    socket.create_connection(server.getsockname()).close()
"""
    with watched([sys.executable, "-c", code]) as watch:
        assert watch.process.wait(30) == 0
    assert [(c.address, c.port) for c in watch.outside] == [("192.0.2.1", 443), ("192.0.2.2", 9)]
    assert any(contact.address == "127.0.0.1" for contact in watch.contacts)


def test_reading_the_notes_of_strace() -> None:
    notes = """
7 connect(3, {sa_family=AF_INET6, sin6_port=htons(443), sin6_flowinfo=htonl(0), inet_pton(AF_INET6, "2001:db8::1", &sin6_addr), sin6_scope_id=0}, 28) = -1 EINPROGRESS
7 connect(4, {sa_family=AF_INET6, sin6_port=htons(80), sin6_flowinfo=htonl(0), inet_pton(AF_INET6, "::1", &sin6_addr), sin6_scope_id=0}, 28) = 0
8 connect(5, {sa_family=AF_INET, sin_port=htons(53), sin_addr=inet_addr("127.0.0.53")}, 16) = 0
8 connect(5, {sa_family=AF_UNIX, sun_path="/run/systemd/resolve/io.systemd.Resolve"}, 42) = 0
9 connect(5, {sa_family=AF_UNIX, sun_path="/run/user/1000/bus"}, 42) = 0
9 --- SIGCHLD {si_signo=SIGCHLD} ---
"""
    outside = [contact for contact in read(notes) if contact.leaves_the_computer]
    assert outside == [
        Contact("2001:db8::1", 443, "7"),
        Contact("127.0.0.53", 53, "8"),
        Contact("/run/systemd/resolve/io.systemd.Resolve", 0, "8"),
    ]


@contextmanager
def running_engine(data: Path) -> Iterator[tuple[Watch, httpx.Client]]:
    env = clean_environment(
        NX_ALLOW_FAKES="1",
        NX_ENABLE_MODULES=",".join(module.name for module in all_modules()),
        NX_TEST_SECRET_STORE="memory",
    )
    command = [sys.executable, "-I", "-m", "nx_engine", "--data-dir", str(data)]
    log = (data.parent / "engine.log").open("w")
    with (
        log,
        watched(
            command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log
        ) as watch,
    ):
        process = watch.process
        assert process.stdin
        assert process.stdout
        process.stdin.write(json.dumps({"protocol": 1, "token": TOKEN}) + "\n")
        process.stdin.flush()
        for line in process.stdout:
            message = json.loads(line)
            assert message["event"] != "failed", message
            if message["event"] == "ready":
                break
        headers = {"Authorization": f"Bearer {TOKEN}"}
        address = f"http://127.0.0.1:{message['port']}/api/v1"
        with httpx.Client(base_url=address, headers=headers, timeout=60, trust_env=False) as http:
            yield watch, http
        process.stdin.close()  # asks for a clean stop
        process.wait(30)


def look_at_everything(http: httpx.Client) -> Mapping[str, int]:
    """Open each list and each overview of the app once."""
    seen = {}
    for path, methods in http.get("/openapi.json").json()["paths"].items():
        if "get" not in methods or "{" in path or path.endswith("/events"):
            continue
        required = [p for p in methods["get"].get("parameters", ()) if p.get("required")]
        if not required:
            seen[path] = http.get(path.removeprefix("/api/v1")).status_code
    return seen


@needs_strace
def test_the_engine_stays_on_this_computer(tmp_path: Path) -> None:
    with running_engine(tmp_path / "data") as (watch, http):
        seen = look_at_everything(http)
        assert len(seen) > 15
        assert seen["/api/v1/security/activity"] == 200
        assert not [path for path, status in seen.items() if status == 500], seen
    assert watch.calls > len(seen), "the watch did not even see the answers of the engine"
    assert watch.outside == []
