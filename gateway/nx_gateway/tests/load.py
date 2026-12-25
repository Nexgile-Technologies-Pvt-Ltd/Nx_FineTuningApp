"""Measure what the gateway adds (NFR-6): ``python -m nx_gateway.tests.load``.

The gateway and a stand-in model run as two processes of their own. The same callers
ask the model directly and through the gateway, in turns, so that both see the same
computer. The difference is what a caller feels. The gateway's own figure stands
beside it.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter

import httpx2

from nx_gateway.listener import make_server, open_socket
from nx_gateway.timing import percentile

from .conftest import KEY, digest, free_port, request, target
from .standin import StandIn

TOKEN = "sample-control-token-for-the-load-test-0123456789"


async def serve_model(wait_seconds: float) -> None:
    model = StandIn()
    model.plan.wait_seconds = wait_seconds
    sock = open_socket("127.0.0.1", 0)
    print(sock.getsockname()[1], flush=True)
    await make_server(model).serve(sockets=[sock])


async def one_run(
    client: httpx2.AsyncClient, url: str, requests: int, per_second: float, stream: bool
) -> tuple[list[float], int]:
    """Start the requests at a steady rate, whether or not earlier ones have ended."""
    times: list[float] = []
    failed = 0
    # About 1,500 tokens of text, so that reading and writing it is part of the figure.
    messages = [{"role": "user", "content": "Sample text for the load test. " * 200}]

    async def ask() -> None:
        nonlocal failed
        begin = perf_counter()
        answer = await client.post(url, json=request(stream=stream, messages=messages))
        times.append((perf_counter() - begin) * 1000)
        complete = answer.text.endswith("data: [DONE]\n\n") if stream else answer.json()
        if answer.status_code != 200 or not complete:
            failed += 1

    begin = perf_counter()
    async with asyncio.TaskGroup() as group:
        for number in range(requests):
            await asyncio.sleep(max(0.0, begin + number / per_second - perf_counter()))
            group.create_task(ask())
    return times, failed


WARM_UP = 50


async def compare(options: argparse.Namespace, model_port: int, gateway_port: int) -> bool:
    model = f"http://127.0.0.1:{model_port}/v1/chat/completions"
    gateway = f"http://127.0.0.1:{gateway_port}/agents/claims/v1/chat/completions"
    limits = httpx2.Limits(max_connections=None, max_keepalive_connections=None)
    good = True
    async with httpx2.AsyncClient(
        limits=limits, trust_env=False, timeout=60, headers={"authorization": f"Bearer {KEY}"}
    ) as client:
        for url in (model, gateway):
            await one_run(client, url, WARM_UP, 50, False)
        for stream in (False, True):
            direct: list[float] = []
            through: list[float] = []
            failures = 0
            for _ in range(options.rounds):
                for url, times in ((model, direct), (gateway, through)):
                    found, failed = await one_run(
                        client, url, options.requests // options.rounds, options.rate, stream
                    )
                    times += found
                    failures += failed
            kind = "streams" if stream else "whole answers"
            print(f"\n{len(through):,} {kind} each way, {options.rate:g} a second")
            for percent in (50, 95, 99):
                straight = percentile(sorted(direct), percent) or 0
                routed = percentile(sorted(through), percent) or 0
                print(
                    f"  p{percent}: direct {straight:7.1f} ms   through the gateway "
                    f"{routed:7.1f} ms   difference {routed - straight:6.1f} ms"
                )
                if percent == 95:
                    good = good and routed - straight < 100
            print(f"  failed requests: {failures}")
            good = good and failures == 0
    return good


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=int, default=1500, help="each way, for each kind")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--rate", type=float, default=100, help="requests a second")
    parser.add_argument("--model-ms", type=float, default=50, help="how long the model waits")
    parser.add_argument("--serve-model", action="store_true", help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.serve_model:
        asyncio.run(serve_model(options.model_ms / 1000))
        return 0

    print(f"{platform.platform()}, Python {platform.python_version()}, {os.cpu_count()} processors")
    print(f"The stand-in model waits {options.model_ms:g} ms before each answer.")
    model = subprocess.Popen(
        [
            *(sys.executable, "-m", "nx_gateway.tests.load", "--serve-model"),
            *("--model-ms", str(options.model_ms)),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    with tempfile.TemporaryDirectory() as folder:
        gateway = subprocess.Popen(
            [sys.executable, "-m", "nx_gateway"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        assert model.stdout and gateway.stdin and gateway.stdout
        try:
            gateway.stdin.write(json.dumps({"token": TOKEN, "folder": str(Path(folder))}) + "\n")
            gateway.stdin.close()
            door = json.loads(gateway.stdout.readline())["control_port"]
            model_port, port = int(model.stdout.readline()), free_port()
            control = httpx2.Client(
                base_url=f"http://127.0.0.1:{door}",
                headers={"authorization": f"Bearer {TOKEN}"},
                trust_env=False,
            )
            with control:
                control.put("/control/settings", json=_bundle(port, model_port)).raise_for_status()
                while control.get("/control/status").json()["state"] != "running":
                    pass
                good = asyncio.run(compare(options, model_port, port))
                sent = WARM_UP + 2 * options.rounds * (options.requests // options.rounds)
                logged = count_entries(control)
                print(f"\n{sent:,} requests, {logged:,} different entries in the log")
                good = good and sent == logged
                own = control.get("/control/status").json()
                print(
                    f"\nThe gateway's own figure: p50 {own['added_ms_p50']:.1f} ms, "
                    f"p95 {own['added_ms_p95']:.1f} ms, from {own['measured_requests']:,} answers"
                )
        finally:
            for process in (gateway, model):
                process.kill()
                process.wait()
    print("Below 100 ms at p95, and nothing is missing." if good else "NOT good enough.")
    return 0 if good else 1


def count_entries(control: httpx2.Client) -> int:
    """Read the log as the engine does, in pages."""
    ids: set[str] = set()
    query: dict[str, str | int] = {}
    while True:
        found = control.get("/control/entries", params=query).json()
        if not found["entries"]:
            return len(ids)
        ids.update(entry["id"] for entry in found["entries"])
        query = {"instance": found["instance"], "after": found["last"]}


def _bundle(port: int, model_port: int) -> dict[str, object]:
    agent = {
        "id": "agent-1",
        "slug": "claims",
        "name": "Sample: Claims agent",
        "project_id": "project-1",
        "target_id": "target-1",
    }
    settings = {
        "schema": "nx.gateway/v1",
        "listen": {"port": port},
        "targets": [target("target-1", f"http://127.0.0.1:{model_port}/v1")],
        "agents": [agent],
        "keys": [{"id": "key-1", "agent_id": "agent-1", "digest": digest(KEY)}],
    }
    return {"settings": settings}


if __name__ == "__main__":
    sys.exit(main())
