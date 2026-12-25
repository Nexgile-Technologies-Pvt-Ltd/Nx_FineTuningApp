"""Measure the shares of a move in steps (RTR-6): ``python -m nx_gateway.tests.shares``.

10,000 requests for each step go through a gateway that runs as a process of its own. In the
middle of each step the gateway is killed and started again, and nobody sends it the settings
a second time. The stand-in models say who got which request.
"""

from __future__ import annotations

import argparse
import asyncio
import random
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

import httpx2

from .conftest import KEY, digest, free_port, request, target
from .load import entries_of, running_gateway, running_model, wait_until_it_runs

AT_ONCE = 32
STEPS = (10, 50, 100)


async def ask(port: int, conversations: list[str]) -> int:
    """Returns how many requests failed."""
    waiting = asyncio.Queue[str]()
    for name in conversations:
        waiting.put_nowait(name)
    failed = 0

    async def one_after_the_other(client: httpx2.AsyncClient) -> None:
        nonlocal failed
        while not waiting.empty():
            headers = {"x-nx-conversation": waiting.get_nowait(), "x-nx-task": "triage"}
            answer = await client.post("/chat/completions", json=request(), headers=headers)
            failed += answer.status_code != 200

    address = f"http://127.0.0.1:{port}/agents/claims/v1"
    headers = {"authorization": f"Bearer {KEY}"}
    async with (
        httpx2.AsyncClient(base_url=address, headers=headers, trust_env=False) as client,
        asyncio.TaskGroup() as group,
    ):
        for _ in range(AT_ONCE):
            group.create_task(one_after_the_other(client))
    return failed


def settings(port: int, old_port: str, new_port: str, step: int) -> dict[str, Any]:
    proofs = [{"task": "triage", "evaluation_id": "sample-run"}]
    agent = {"id": "agent-1", "slug": "claims", "name": "Sample: Claims agent"}
    move = {"id": "sample-move", "task": "triage", "step": step + 1, "percent": STEPS[step]}
    return {
        "schema": "nx.gateway/v1",
        "listen": {"port": port},
        "targets": [
            target(name, f"http://127.0.0.1:{int(model)}/v1", version_id=name, proofs=proofs)
            for name, model in (("old", old_port), ("new", new_port))
        ],
        "agents": [agent | {"project_id": "project-1", "target_id": "old"}],
        "keys": [{"id": "key-1", "agent_id": "agent-1", "digest": digest(KEY)}],
        "policy": {"version_id": "sample", "number": 1, "tasks": ["triage"]},
        "moves": [move | {"from_target_id": "old", "to_target_id": "new"}],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=int, default=10_000, help="for each step")
    parser.add_argument("--seed", type=int, default=174)
    options = parser.parse_args()
    names = random.Random(options.seed)
    # Each conversation asks twice: once before the restart, and once after it.
    conversations = [f"{names.getrandbits(64):016x}" for _ in range(options.requests // 2)]
    good, port, on_new = True, free_port(), set[str]()
    with (
        running_model(0) as old,
        running_model(0) as new,
        tempfile.TemporaryDirectory() as folder,
    ):
        for step, percent in enumerate(STEPS):
            failed, log = 0, dict[str, dict[str, Any]]()
            for start in range(2):
                with running_gateway(Path(folder)) as control:
                    if start == 0:
                        bundle = {"settings": settings(port, old, new, step)}
                        control.put("/control/settings", json=bundle).raise_for_status()
                    wait_until_it_runs(control)
                    failed += asyncio.run(ask(port, conversations))
                    log |= entries_of(control)
            # The restart leaves a note about itself in the log, and that is no request.
            entries = [e for e in log.values() if e.get("rollout_step") == step + 1]
            answers = Counter(entry["target_id"] for entry in entries)
            models: dict[str, set[str]] = {}
            for entry in entries:
                models.setdefault(entry["conversation_digest"], set()).add(entry["target_id"])
            changed = sum(len(found) > 1 for found in models.values())
            now_new = {who for who, found in models.items() if "new" in found}
            left = len(on_new - now_new)
            measured = 100 * answers["new"] / answers.total()
            print(
                f"Step {percent:3}%: {answers.total():,} requests, measured {measured:.2f}%, "
                f"{failed} failed, {changed} conversations changed at the restart, "
                f"{left} went back to the old version"
            )
            good = good and abs(measured - percent) < 2 and not (failed or changed or left)
            good = good and answers.total() == 2 * len(conversations)
            on_new = now_new
    print("Each share is within 2 percentage points." if good else "NOT good enough.")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
