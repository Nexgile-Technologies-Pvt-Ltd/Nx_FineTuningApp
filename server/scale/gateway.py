"""Finds out how many requests a second one gateway can take, and what a burst does to it (NFR-6, NFR-8).

    uv run python -m server.scale.gateway

The gateway, a stand-in model and the callers run as programs of their own. The same callers ask the model directly and
through the gateway at the same rate, so the difference is what the gateway adds. The rates begin with the average of
20 billion tokens a month and with five times that, and then grow until the gateway adds more than 100 ms at p95.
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
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx2  # egress: a tool of the developers, on this computer only
from nx_gateway.listener import make_server, open_socket
from nx_gateway.tests.conftest import KEY, digest, free_port, target
from nx_gateway.tests.load import entries_of, running, running_gateway, wait_until_it_runs
from nx_gateway.tests.standin import StandIn
from nx_gateway.timing import percentile

TOKENS_OF_A_MONTH = 20_000_000_000
TOKENS_OF_A_REQUEST = 2_000
MONTH = 30 * 24 * 3600
AVERAGE = TOKENS_OF_A_MONTH / TOKENS_OF_A_REQUEST / MONTH
MORE_RATES = (50, 100, 150, 200, 300, 400, 600, 800)
QUESTION, ANSWER = "Some words. " * 533, "Some words. " * 133
"""About 1,600 and 400 tokens, with four letters for each token."""
MOST_ADDED_MS = 100.0
"""NFR-6, at p95."""
ASK = "/chat/completions"  # llm: this measures the gateway, with a stand-in for the model
CALLERS = 3
"""Programs that ask. One alone would be slower than the gateway."""


class Model(StandIn):
    """Answers a limited number of requests at a time, as a real model does. The others wait in its queue."""

    def __init__(self, places: int, seconds: float) -> None:
        super().__init__()
        self._places = asyncio.Semaphore(places)
        self._seconds = seconds
        self.plan.text = ANSWER

    async def _answer(self, path: str, payload: dict[str, Any], send: Any) -> None:
        async with self._places:
            await asyncio.sleep(self._seconds)
            await super()._answer(path, payload, send)


async def _serve(places: int, seconds: float) -> None:
    listener = open_socket("127.0.0.1", 0)
    print(listener.getsockname()[1], flush=True)
    await make_server(Model(places, seconds)).serve(sockets=[listener])


async def _ask(url: str, requests: int, rate: float) -> list[tuple[float, str]]:
    """Start each request at its time, whether or not the ones before it have ended. No rate: all at once."""
    found: list[tuple[float, str]] = []
    content = json.dumps(
        {"model": "auto", "stream": True, "messages": [{"role": "user", "content": QUESTION}]}
    )
    headers = {"authorization": f"Bearer {KEY}", "content-type": "application/json"}
    limits = httpx2.Limits(max_connections=None, max_keepalive_connections=None)

    async def one(client: httpx2.AsyncClient) -> None:
        began = time.perf_counter()
        try:
            answer = await client.post(url, content=content)
        except httpx2.HTTPError as error:
            result = type(error).__name__
        else:
            whole = answer.status_code == 200 and answer.text.endswith("data: [DONE]\n\n")
            result = "answered" if whole else _reason(answer)
        found.append(((time.perf_counter() - began) * 1000, result))

    async with (
        httpx2.AsyncClient(limits=limits, trust_env=False, timeout=300, headers=headers) as client,
        asyncio.TaskGroup() as group,
    ):
        began = time.perf_counter()
        for number in range(requests):
            if rate:
                await asyncio.sleep(max(0.0, began + number / rate - time.perf_counter()))
            group.create_task(one(client))
    return found


def _reason(answer: httpx2.Response) -> str:
    try:
        code = f"{answer.status_code} {answer.json()['error']['code']}"
        return f"{code}, with the time to wait" if "retry-after" in answer.headers else code
    except (ValueError, KeyError, TypeError):
        return f"{answer.status_code}, cut off"


def ask(url: str, requests: int, rate: float) -> tuple[list[float], Counter[str]]:
    """Let several programs ask at the same time. Return the milliseconds in order, and the results."""

    def one(number: int) -> list[tuple[float, str]]:
        its = requests // CALLERS + (number < requests % CALLERS)
        command = [sys.executable, "-m", "server.scale.gateway", "--ask", url]
        done = subprocess.run(
            [*command, "--requests", str(its), "--rate", str(rate / CALLERS)],
            capture_output=True,
            text=True,
            check=True,
        )
        return [(float(ms), str(result)) for ms, result in json.loads(done.stdout)]

    with ThreadPoolExecutor(CALLERS) as pool:
        found = [it for some in pool.map(one, range(CALLERS)) for it in some]
    return sorted(ms for ms, _ in found), Counter(result for _, result in found)


def _settings(port: int, model_port: int, revision: int, per_minute: int) -> dict[str, Any]:
    price = {
        "id": "price-1",
        "currency": "USD",
        "starts_on": "2026-01-01",
        "rates": [{"input_micros": 1_000_000, "output_micros": 2_000_000}],
    }
    agent = {
        "id": "agent-1",
        "slug": "claims",
        "name": "Sample: Claims agent",
        "project_id": "project-1",
        "target_id": "target-1",
    }
    budget = {
        "id": "budget-1",
        "name": "Sample budget",
        "agent_id": "agent-1",
        "currency": "USD",
        "limit_picos": 10**18,
        "used_picos": 0,
    }
    key = {
        "id": "key-1",
        "agent_id": "agent-1",
        "digest": digest(KEY),
        "requests_per_minute": per_minute,
        "tokens_per_minute": 10**12,
    }
    return {
        "settings": {
            "schema": "nx.gateway/v1",
            "revision": revision,
            "listen": {"port": port},
            "targets": [
                target("target-1", f"http://127.0.0.1:{model_port}/v1", prices=[price], kind="open")
            ],
            "agents": [agent],
            "keys": [key],
            "budgets": {"each": [budget]},
        }
    }


def _rates(model_port: int, port: int, control: httpx2.Client, seconds: float) -> None:
    print(
        "| Requests a second | Tokens a month | Asked | p50 added | p95 added | p99 added | Lost |"
    )
    print("| --- | --- | --- | --- | --- | --- | --- |")
    for rate in (AVERAGE, 5 * AVERAGE, *MORE_RATES):
        requests = max(200, round(rate * seconds))
        direct, _ = ask(f"http://127.0.0.1:{model_port}/v1{ASK}", requests, rate)
        through, results = ask(f"http://127.0.0.1:{port}/agents/claims/v1{ASK}", requests, rate)
        added = [
            (percentile(through, percent) or 0) - (percentile(direct, percent) or 0)
            for percent in (50, 95, 99)
        ]
        lost = results.total() - results["answered"]
        tokens = rate * MONTH * TOKENS_OF_A_REQUEST / 1e9
        cells = [f"{ms:,.1f} ms" for ms in added]
        print(
            f"| {rate:,.1f} | {tokens:,.0f} billion | {requests:,} | {' | '.join(cells)} | "
            f"{lost or 'none'} |",
            flush=True,
        )
        if added[1] > MOST_ADDED_MS or lost:
            print(f"\nToo slow at {rate:,.0f} requests a second. {dict(results)}")
            return
    print(f"\nFast enough at every rate up to {MORE_RATES[-1]} requests a second.")


def _burst(port: int, control: httpx2.Client, requests: int, what: str) -> None:
    """Everybody asks at the same moment, and each of them has to get an answer or a reason."""
    entries_of(control)  # The gateway forgets what somebody has read.
    began = time.monotonic()
    took, results = ask(f"http://127.0.0.1:{port}/agents/claims/v1{ASK}", requests, 0)
    seconds = time.monotonic() - began
    logged = len(entries_of(control))
    counts = ", ".join(f"{count:,} {result}" for result, count in sorted(results.items()))
    print(
        f"- **{what}:** {requests:,} requests at once: {counts}. The last answer came after {seconds:.0f} s, half of "
        f"them within {(percentile(took, 50) or 0) / 1000:.1f} s. Entries in the log: {logged:,}."
    )


def main() -> None:
    """Measure, and print Markdown."""
    options = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    options.add_argument("--seconds", type=float, default=15, help="for each rate")
    options.add_argument("--burst", type=int, default=2_000, help="requests at once")
    options.add_argument("--only", choices=["rates", "burst"])
    options.add_argument("--serve", nargs=2, type=float, help=argparse.SUPPRESS)
    options.add_argument("--ask", help=argparse.SUPPRESS)
    options.add_argument("--requests", type=int, help=argparse.SUPPRESS)
    options.add_argument("--rate", type=float, help=argparse.SUPPRESS)
    given = options.parse_args()
    if given.serve:
        return asyncio.run(_serve(int(given.serve[0]), given.serve[1]))
    if given.ask:
        print(json.dumps(asyncio.run(_ask(given.ask, given.requests, given.rate))))
        return None
    print(f"{platform.system()} {platform.machine()}, {os.cpu_count()} processor cores\n")
    print(
        f"{TOKENS_OF_A_MONTH:,} tokens a month / {TOKENS_OF_A_REQUEST:,} for each request / {MONTH:,} s = "
        f"{AVERAGE:.2f} requests a second on average, and {5 * AVERAGE:.1f} at five times that.\n"
    )
    with tempfile.TemporaryDirectory() as folder:
        serve = ["server.scale.gateway", "--serve"]
        with (
            running([*serve, "100000", "0.05"]) as fast,
            running([*serve, "32", "0.5"]) as small,
            running_gateway(Path(folder)) as control,
        ):
            port = free_port()

            def use(revision: int, model_port: str, per_minute: int = 10**6) -> None:
                body = _settings(port, int(model_port), revision, per_minute)
                control.put("/control/settings", json=body).raise_for_status()
                wait_until_it_runs(control)

            if given.only != "rates":
                print("A burst after a quiet time:\n")
                # This comes first, because the limit of the key counts everything of the last minute.
                use(1, small, per_minute=given.burst // 4)
                _burst(
                    port, control, given.burst, f"The key may ask {given.burst // 4} times a minute"
                )
                use(2, small)
                _burst(
                    port, control, given.burst, "A model with 32 places, each answer takes 0.5 s"
                )
            if given.only != "burst":
                use(3, fast)
                print()
                _rates(int(fast), port, control, given.seconds)
    return None


if __name__ == "__main__":
    main()
