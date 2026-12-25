"""Measures the decision log with one million made-up entries. Not part of the tests:

    uv run python -m nx_engine.modules.router.tests.log_load

It prints the time of each kind of search. The limit is 2 seconds (proposed, #177).
"""

from __future__ import annotations

import itertools
import json
import random
import sqlite3
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

from nx_gateway.ids import new_id
from nx_gateway.log import Entry
from nx_gateway.log import Result as GatewayResult

from nx_engine.contracts.router import DecisionFilter, Result, UsageGroup
from nx_engine.modules.router.models import DecisionRow

from .support import World

LIMIT_SECONDS = 2.0
END = datetime(2026, 12, 1, tzinfo=UTC)
DAYS = 100
TARGETS = [new_id() for _ in range(12)]
PROJECTS = [new_id() for _ in range(5)]
AGENTS = [new_id() for _ in range(40)]
POLICIES = [new_id() for _ in range(40)]
TASKS = [f"sample-task-{n}" for n in range(25)]


def sample_entry(number: int, at: datetime) -> dict[str, Any]:
    target = random.choice(TARGETS)
    decision = {
        "unknown_task": False,
        "rule_ids": ["sample-rule"],
        "limit_ids": [],
        "unknown_details": [],
        "reason": "Sample: made up for a measurement.",
        "plan": [target],
        "candidates": [
            {
                "target_id": name,
                "target_name": f"Sample: {name}",
                "kind": "open",
                "verdict": "chosen" if name == target else "not_needed",
                "reason_code": "router.price",
                "reason": "It passed the tests.",
                "proof": None,
                "version_id": None,
                "currency": "USD",
                "price_id": "sample-price",
                "cost_picos": random.randrange(10**9),
            }
            for name in {target, random.choice(TARGETS)}
        ],
    }
    entry = Entry(
        id=new_id(),
        at=at,
        operation="chat/completions",
        project_id=PROJECTS[number % 5],
        agent_id=random.choice(AGENTS),
        key_id="sample-key",
        target_id=target,
        kind="open",
        policy_version_id=POLICIES[0],
        policy_number=1,
        task=random.choice(TASKS),
        decision=decision,
        user_digest=f"{random.randrange(20_000):032x}",
        conversation_digest=f"{random.randrange(200_000):032x}",
        result=random.choices(
            [GatewayResult.ANSWERED, GatewayResult.FAILED, GatewayResult.INTERRUPTED],
            [990, 9, 1],
        )[0],
        status=200,
        input_tokens=random.randrange(5_000),
        output_tokens=random.randrange(900),
        first_token_ms=random.uniform(50, 900),
        total_ms=random.uniform(900, 9_000),
        added_ms=random.uniform(1, 6),
    )
    return entry.as_dict()


def fill(path: Path, count: int) -> None:
    """Copy the stored sample entries with new IDs and values, straight into the file."""
    connection = sqlite3.connect(path)
    names = [column.name for column in DecisionRow.__table__.columns]
    found = connection.execute(f"SELECT {', '.join(names)} FROM router_decisions").fetchall()
    samples = [dict(zip(names, row, strict=True)) for row in found]
    start, step = END - timedelta(days=DAYS), timedelta(days=DAYS) / count

    def rows() -> Iterator[tuple[Any, ...]]:
        turns = itertools.cycle(samples)
        for number in range(len(samples) + 1, count + 1):
            at = (start + step * number).strftime("%Y-%m-%d %H:%M:%S.%f")
            row = next(turns) | {
                "position": number,
                "id": f"{number:036d}",
                "at": at,
                "agent_id": random.choice(AGENTS),
                "task": random.choice(TASKS),
                "user_digest": f"{random.randrange(20_000):032x}",
                "conversation_digest": f"{random.randrange(200_000):032x}",
                "total_ms": random.uniform(900, 9_000),
                "policy_version_id": POLICIES[number * len(POLICIES) // (count + 1)],
            }
            yield tuple(row.values())

    # Only the filling is fast and careless. The measured searches use the app's own settings.
    connection.execute("PRAGMA synchronous = OFF")
    connection.execute("PRAGMA cache_size = -500000")
    with connection:
        marks = ", ".join("?" * len(names))
        connection.execute("DELETE FROM router_decisions")
        connection.executemany(f"INSERT INTO router_decisions VALUES ({marks})", rows())
    connection.close()


def main(count: int) -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        world = World(Path(folder))
        try:
            return measure(world, count)
        finally:
            world.close()


def measure(world: World, count: int) -> int:
    log = world.router.log
    world.router.change_listen(17860, network_access=False)
    start = END - timedelta(days=DAYS)
    entries = [{"number": n} | sample_entry(n, start) for n in range(1, 5_001)]
    began = time.perf_counter()
    for first in range(0, len(entries), 1_000):
        log.store("sample-instance", entries[first : first + 1_000])
    print(f"stored {len(entries) / (time.perf_counter() - began):,.0f} entries a second")
    began = time.perf_counter()
    path = world.database.file
    assert path is not None
    fill(path, count)
    size = path.stat().st_size
    print(f"{count:,} entries made in {time.perf_counter() - began:.0f} s")
    print(f"{size / 1e6:,.0f} MB, {size / count:,.0f} bytes for each entry")

    first_week = DecisionFilter(since=start, until=start + timedelta(days=7))
    filters = {
        "the newest": DecisionFilter(),
        "one agent": DecisionFilter(agent_id=AGENTS[3]),
        "one agent, task and model": DecisionFilter(
            agent_id=AGENTS[3], task=TASKS[4], target_id=TARGETS[5]
        ),
        "interrupted": DecisionFilter(results=frozenset({Result.INTERRUPTED})),
        "refused, of which there are none": DecisionFilter(results=frozenset({Result.REFUSED})),
        "the first week": first_week,
        "one agent in the first week": DecisionFilter(
            since=first_week.since, until=first_week.until, agent_id=AGENTS[3]
        ),
        "an old policy version": DecisionFilter(policy_version_id=POLICIES[1]),
        "an unknown agent": DecisionFilter(agent_id="nobody"),
        "one person": DecisionFilter(user_digest=f"{17:032x}"),
        "a person who is not there": DecisionFilter(user_digest="nobody"),
        "one conversation": DecisionFilter(conversation_digest=f"{17:032x}"),
        "unknown task, none": DecisionFilter(unknown_task=True),
    }
    middle = f"{count // 2:036d}"
    work: dict[str, Callable[[], object]] = {"one entry by its ID": lambda: log.get(middle)}
    for name, where in filters.items():
        work[f"search: {name}"] = partial(log.page, where, limit=50)
    week = DecisionFilter(since=END - timedelta(days=7))
    work["sums: everything, by model"] = lambda: log.usage(None, [UsageGroup.TARGET])
    work["sums: the last week, by task"] = lambda: log.usage(week, [UsageGroup.TASK])
    work["times: the last week"] = lambda: log.latency(week)
    work["times: everything"] = lambda: log.latency(None)
    slow = 0
    for name, call in work.items():
        times = []
        for _ in range(2):
            began = time.perf_counter()
            call()
            times.append(time.perf_counter() - began)
        slow += max(times) >= LIMIT_SECONDS and name.startswith(("search", "one"))
        print(f"{max(times) * 1000:8.0f} ms  {name}")
    if "--keep" not in sys.argv:
        began = time.perf_counter()
        world.router.history.change_days(3650)
        gone = world.router.history._summarise_group(start + timedelta(days=1))
        print(f"{gone:,} entries summarised in {time.perf_counter() - began:.2f} s")
    print(json.dumps({"entries": count, "searches_over_the_limit": slow}))
    return 1 if slow else 0


if __name__ == "__main__":
    raise SystemExit(main(int(sys.argv[1]) if len(sys.argv) > 1 else 1_000_000))
