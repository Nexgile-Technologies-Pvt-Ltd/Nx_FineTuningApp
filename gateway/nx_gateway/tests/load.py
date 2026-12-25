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
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from time import perf_counter, sleep
from typing import Any

import httpx2

from nx_gateway.familiar import learn
from nx_gateway.listener import make_server, open_socket
from nx_gateway.timing import percentile

from .conftest import KEY, digest, free_port, request, target
from .standin import StandIn
from .test_learned import router_model

#: About 1,500 tokens of text, so that reading and writing it is part of the figure.
SAME_WORDS = "Sample text for the load test. " * 200
#: A router model has more to do when every word is another one.
OTHER_WORDS = " ".join(
    f"{a}{b}{c}ing" for a in "bdfgklmnprst" for b in "aeiou" for c in "bdfgklmnprst"
)
TOKEN = "sample-control-token-for-the-load-test-0123456789"


async def serve_model(wait_seconds: float) -> None:
    model = StandIn()
    model.plan.wait_seconds = wait_seconds
    sock = open_socket("127.0.0.1", 0)
    print(sock.getsockname()[1], flush=True)
    await make_server(model).serve(sockets=[sock])


async def one_run(
    client: httpx2.AsyncClient,
    url: str,
    requests: int,
    per_second: float,
    stream: bool,
    text: str = SAME_WORDS,
) -> tuple[list[float], int]:
    """Start the requests at a steady rate, whether or not earlier ones have ended."""
    times: list[float] = []
    failed = 0
    messages = [{"role": "user", "content": text}]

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
    headers = {"authorization": f"Bearer {KEY}", "x-nx-task": "triage"}
    text = OTHER_WORDS if options.router_model else SAME_WORDS
    async with httpx2.AsyncClient(
        limits=limits, trust_env=False, timeout=60, headers=headers
    ) as client:
        for url in (model, gateway):
            await one_run(client, url, WARM_UP, 50, False, text)
        for stream in (False, True):
            direct: list[float] = []
            through: list[float] = []
            failures = 0
            for _ in range(options.rounds):
                for url, times in ((model, direct), (gateway, through)):
                    found, failed = await one_run(
                        client, url, options.requests // options.rounds, options.rate, stream, text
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


@contextmanager
def running(command: Sequence[str], first_line: str = "") -> Iterator[str]:
    """Run a process and give what it says first. It ends with the block."""
    process = subprocess.Popen(
        [sys.executable, "-m", *command], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    assert process.stdin and process.stdout
    try:
        process.stdin.write(first_line)
        process.stdin.close()
        yield process.stdout.readline()
    finally:
        process.kill()
        process.wait()
        process.stdout.close()


@contextmanager
def running_gateway(folder: Path) -> Iterator[httpx2.Client]:
    """The gateway as a process of its own, and the way to control it."""
    first_line = json.dumps({"token": TOKEN, "folder": str(folder)}) + "\n"
    with (
        running(["nx_gateway"], first_line) as answer,
        httpx2.Client(
            base_url=f"http://127.0.0.1:{json.loads(answer)['control_port']}",
            headers={"authorization": f"Bearer {TOKEN}"},
            trust_env=False,
        ) as control,
    ):
        yield control


def running_model(wait_ms: float) -> AbstractContextManager[str]:
    """Gives the port."""
    options = ["--serve-model", "--model-ms", str(wait_ms)]
    return running(["nx_gateway.tests.load", *options])


def wait_until_it_runs(control: httpx2.Client) -> None:
    while control.get("/control/status").json()["state"] != "running":
        sleep(0.01)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=int, default=1500, help="each way, for each kind")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--rate", type=float, default=100, help="requests a second")
    parser.add_argument("--model-ms", type=float, default=50, help="how long the model waits")
    parser.add_argument(
        "--hard-cases", action="store_true", help="look at each answer for signs of a hard case"
    )
    parser.add_argument(
        "--shadow-ms",
        type=float,
        help="each request gets a shadow, too, whose model waits this long",
    )
    parser.add_argument(
        "--router-model", action="store_true", help="a router model reads each question"
    )
    parser.add_argument("--serve-model", action="store_true", help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.serve_model:
        asyncio.run(serve_model(options.model_ms / 1000))
        return 0

    print(f"{platform.platform()}, Python {platform.python_version()}, {os.cpu_count()} processors")
    print(f"The stand-in model waits {options.model_ms:g} ms before each answer.")
    with (
        tempfile.TemporaryDirectory() as folder,
        running_model(options.model_ms) as model_port,
        running_model(options.shadow_ms or 0) as shadow_port,
        running_gateway(Path(folder)) as control,
    ):
        port = free_port()
        in_shadow = None if options.shadow_ms is None else int(shadow_port)
        bundle = _bundle(
            port, int(model_port), hard_cases=options.hard_cases, shadow_port=in_shadow
        )
        if options.router_model:
            _add_router_model(bundle)
        control.put("/control/settings", json=bundle).raise_for_status()
        wait_until_it_runs(control)
        good = asyncio.run(compare(options, int(model_port), port))
        sent = WARM_UP + 2 * options.rounds * (options.requests // options.rounds)
        entries = entries_of(control)
        shadows = [entry["shadow"] for entry in entries.values() if "shadow" in entry]
        logged = len(entries) - len(shadows)
        print(f"\n{sent:,} requests, {logged:,} different entries in the log")
        if options.shadow_ms is not None:
            counts = Counter(shadow["result"] for shadow in shadows)
            print(f"In shadow, with a model that waits {options.shadow_ms:g} ms: {dict(counts)}")
            good = good and counts["answered"] > 0
        good = good and sent == logged
        if options.router_model:
            read = sum("router_model" in entry["details"] for entry in entries.values())
            print(f"A router model read {read:,} of the questions")
            good = good and read == logged
        own = control.get("/control/status").json()
        print(
            f"\nThe gateway's own figure: p50 {own['added_ms_p50']:.1f} ms, "
            f"p95 {own['added_ms_p95']:.1f} ms, from {own['measured_requests']:,} answers"
        )
    print("Below 100 ms at p95, and nothing is missing." if good else "NOT good enough.")
    return 0 if good else 1


def entries_of(control: httpx2.Client) -> dict[str, dict[str, Any]]:
    """Read the log as the engine does, in pages. The key is the ID of the request."""
    entries: dict[str, dict[str, Any]] = {}
    query: dict[str, str | int] = {}
    while True:
        found = control.get("/control/entries", params=query).json()
        if not found["entries"]:
            return entries
        entries |= {entry["id"]: entry for entry in found["entries"]}
        query = {"instance": found["instance"], "after": found["last"]}


def _bundle(
    port: int, model_port: int, *, hard_cases: bool, shadow_port: int | None
) -> dict[str, dict[str, Any]]:
    agent = {
        "id": "agent-1",
        "slug": "claims",
        "name": "Sample: Claims agent",
        "project_id": "project-1",
        "target_id": "target-1",
    }
    # Limits and a budget that nobody reaches, so that checking them is part of the figure.
    key = {
        "id": "key-1",
        "agent_id": "agent-1",
        "digest": digest(KEY),
        "requests_per_minute": 10**6,
        "tokens_per_minute": 10**12,
    }
    budget = {
        "id": "budget-1",
        "name": "Sample budget",
        "agent_id": "agent-1",
        "currency": "USD",
        "limit_picos": 10**18,
        "used_picos": 0,
    }
    price = {
        "id": "price-1",
        "currency": "USD",
        "starts_on": "2026-01-01",
        "rates": [{"input_micros": 1_000_000, "output_micros": 2_000_000}],
    }
    model = target("target-1", f"http://127.0.0.1:{model_port}/v1", prices=[price], kind="open")
    policy: dict[str, Any] | None = None
    if hard_cases:
        # Every sign is looked for, and none is found.
        profile = learn("Sample text for the load test. " * 200 for _ in range(100))
        assert profile is not None
        model["familiar"] = profile.model_dump()
        rule = {"id": "hard-1", "name": "Sample", "to": "target-2", "least_confidence": 0.5}
        rule |= {"checks": ["empty", "cut_off", "not_json", "tool_call"], "unfamiliar": True}
        policy = {"version_id": "policy-1", "number": 1, "hard_cases": [rule]}
    targets = [model, model | {"id": "target-2"}]
    shadows, budgets = [], [budget]
    if shadow_port is not None:
        proofs = [{"task": "triage", "evaluation_id": "run"}]
        targets[0] = model | {"proofs": proofs}
        # This way to write the address makes it a service, whose shadows never give way.
        other = target("shadow", f"http://127.1:{shadow_port}/v1", prices=[price], proofs=proofs)
        targets.append(other)
        shadows = [{"id": "s", "task": "triage", "target_id": "shadow", "percent": 100}]
        budgets.append(budget | {"id": "budget-2", "agent_id": None, "shadow_id": "s"})
        rules = [{"id": "r", "name": "Sample", "candidates": ["target-1"]}]
        policy = (policy or {"version_id": "policy-1", "number": 1}) | {
            "tasks": ["triage"],
            "rules": rules,
        }
    settings = {
        "schema": "nx.gateway/v1",
        "listen": {"port": port},
        "targets": targets,
        "policy": policy,
        "agents": [agent],
        "keys": [key],
        "budgets": {"each": budgets},
        "shadows": shadows,
    }
    return {"settings": settings}


def _add_router_model(bundle: dict[str, dict[str, Any]]) -> None:
    """It chooses between five models, with ten votes for each."""
    settings, names = bundle["settings"], [f"model-{n}" for n in range(5)]
    proofs = [{"task": "triage", "evaluation_id": "run"}]
    model = settings["targets"][0]
    settings["targets"] += [model | {"id": name, "proofs": proofs} for name in names]
    settings["policy"] = (settings["policy"] or {"version_id": "policy-1", "number": 1}) | {
        "tasks": ["triage"],
        "rules": [{"id": "rule", "name": "Sample", "candidates": names}],
    }
    words = dict.fromkeys(OTHER_WORDS.split()[::7], 0.1)
    known = [{"target_id": name, "version_id": "version-1"} for name in names]
    settings["learned"] = [router_model(dict.fromkeys(names, words), models=known, votes=10)]


if __name__ == "__main__":
    sys.exit(main())
