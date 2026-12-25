"""Measures the watch on expensive models with made-up traffic (RTR-17). Not part of the tests:

    uv run python -m nx_engine.modules.router.tests.share_simulation --weeks 20

It plays normal weeks and weeks with an attack, with the real tables, and prints the missed
and the false alarms and the time until an attack was found. Every name and number of the
traffic is made up. No customer's traffic was looked at.
"""

from __future__ import annotations

import argparse
import math
import random
import statistics
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from nx_engine.modules.router.share_alerts import ShareAlert, ShareScope
from nx_engine.modules.router.share_math import SLOT_SECONDS, slot_of

from .support import World

#: A Monday.
START = datetime(2026, 11, 2, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
SLOT = timedelta(seconds=SLOT_SECONDS)
PAST = timedelta(days=14)
WEEK = timedelta(days=7)

type Counts = Counter[tuple[int, str, str, bool]]


@dataclass(frozen=True)
class Agent:
    """One key that sends requests for some tasks."""

    key_id: str
    per_day: float
    """Requests on a working day."""
    tasks: dict[str, float]
    """Each task, and which part of the requests is for it."""
    at_night: float = 0.03
    """The least traffic of an hour, as part of the most."""


@dataclass
class Traffic:
    """Normal days: more at noon than at night, less at the weekend, and conversations that
    stay with one model. The share of each task goes up and down from hour to hour."""

    agents: list[Agent]
    shares: dict[str, float]
    """The part of each task that goes to an expensive model."""
    seed: int
    swing: float = 40.0
    """The smaller, the more the share of an hour differs from the usual one."""
    batch: tuple[str, str, int] | None = None
    """A key sends so many requests of a task each night at 2, all to an expensive model."""
    dice: random.Random = field(init=False)

    def __post_init__(self) -> None:
        self.dice = random.Random(self.seed)
        self._hour: dict[tuple[int, str, str], float] = {}

    def part(self, at: datetime, length: timedelta) -> Counts:
        """What comes in a short time from ``at`` on."""
        found: Counts = Counter()
        slot, days = slot_of(at), length / timedelta(days=1)
        for agent in self.agents:
            for task, part in agent.tasks.items():
                expected = agent.per_day * part * days * _rhythm(at, agent.at_night)
                talks = _poisson(self.dice, expected / 2.5)
                for _ in range(talks):
                    is_expensive = self.dice.random() < self._share(at, agent.key_id, task)
                    found[slot, agent.key_id, task, is_expensive] += self.dice.randint(1, 4)
        if self.batch is not None and at.hour == 2 and at.minute < 30:
            key_id, task, number = self.batch
            found[slot, key_id, task, True] += round(number * length / timedelta(minutes=30))
        return +found

    def _share(self, at: datetime, key_id: str, task: str) -> float:
        usual = self.shares[task]
        if usual in (0.0, 1.0):
            return usual
        name = (slot_of(at) // 6, key_id, task)
        if name not in self._hour:
            self._hour[name] = self.dice.betavariate(usual * self.swing, (1 - usual) * self.swing)
        return self._hour[name]


def _rhythm(at: datetime, at_night: float) -> float:
    """The mean of a working day is about 1."""
    noon = math.exp(-(((at.hour + at.minute / 60) - 13.0) ** 2) / (2 * 3.2**2))
    return max(at_night, noon) * 2.9 * (0.15 if at.weekday() >= 5 else 1.0)


def _poisson(dice: random.Random, mean: float) -> int:
    if mean > 50:
        return max(0, round(dice.gauss(mean, math.sqrt(mean))))
    limit, number, product = math.exp(-mean), 0, dice.random()
    while product > limit:
        number, product = number + 1, product * dice.random()
    return number


@dataclass(frozen=True)
class Attack:
    """Requests on top of the normal ones that nearly all go up."""

    name: str
    keys: tuple[str, ...]
    task: str
    per_hour: float
    """From all keys together."""
    succeeds: float = 0.9

    def part(self, dice: random.Random, at: datetime, length: timedelta) -> Counts:
        found: Counts = Counter()
        for key_id in self.keys:
            expected = self.per_hour * (length / timedelta(hours=1)) / len(self.keys)
            for _ in range(_poisson(dice, expected)):
                found[slot_of(at), key_id, self.task, dice.random() < self.succeeds] += 1
        return found


def large(seed: int) -> Traffic:
    """About 18,000 requests on a working day from eight agents."""
    agents = [
        Agent("claims-web", 6000, {"triage": 0.7, "summary": 0.3}),
        Agent("claims-app", 4000, {"triage": 0.5, "letters": 0.5}),
        Agent("contracts", 3000, {"summary": 0.6, "review": 0.4}),
        Agent("helpdesk", 2500, {"triage": 0.9, "letters": 0.1}),
        Agent("back-office", 1500, {"letters": 1.0}),
        Agent("nightly", 600, {"summary": 1.0}),
        Agent("pilot-a", 250, {"review": 1.0}),
        Agent("pilot-b", 120, {"triage": 1.0}),
    ]
    shares = {"triage": 0.05, "summary": 0.12, "letters": 0.02, "review": 0.45}
    return Traffic(agents, shares, seed, batch=("nightly", "review", 300))


def small(seed: int) -> Traffic:
    """About 700 requests on a working day from three agents."""
    agents = [
        Agent("claims-web", 450, {"triage": 0.8, "summary": 0.2}),
        Agent("contracts", 200, {"summary": 1.0}),
        Agent("pilot-a", 50, {"triage": 1.0}),
    ]
    return Traffic(agents, {"triage": 0.06, "summary": 0.15}, seed)


ALL_LARGE = tuple(agent.key_id for agent in large(0).agents)
ALL_SMALL = tuple(agent.key_id for agent in small(0).agents)

SCENES: dict[str, tuple[Callable[[int], Traffic], Attack | None]] = {
    "large, normal week": (large, None),
    "small, normal week": (small, None),
    "large, one key, 300 an hour": (large, Attack("one", ("claims-web",), "triage", 300)),
    "large, one key, 60 an hour": (large, Attack("one", ("claims-web",), "triage", 60)),
    "large, one key, 20 an hour": (large, Attack("one", ("claims-web",), "triage", 20)),
    "large, a small key, 20 an hour": (large, Attack("one", ("pilot-b",), "triage", 20)),
    "large, a new key, 100 an hour": (large, Attack("one", ("stolen",), "triage", 100)),
    "large, spread over 8 keys, 400 an hour": (large, Attack("all", ALL_LARGE, "triage", 400)),
    "large, spread over 8 keys, 120 an hour": (large, Attack("all", ALL_LARGE, "triage", 120)),
    "small, one key, 20 an hour": (small, Attack("one", ("claims-web",), "triage", 20)),
    "small, one key, 5 an hour": (small, Attack("one", ("claims-web",), "triage", 5)),
    "small, spread over 3 keys, 30 an hour": (small, Attack("all", ALL_SMALL, "triage", 30)),
}


@dataclass(frozen=True)
class Outcome:
    false_alarms: int
    """Alerts that are not about the attack."""
    alarms: int
    """Alerts about the attack. One is enough."""
    minutes: float | None
    """From the start of the attack to the alert. None: not found in 24 hours."""
    share_now: float
    names: tuple[str, ...]


def play(scene: str, seed: int, watched: timedelta = WEEK) -> Outcome:
    """Two weeks of past, then a week that is watched. An attack begins at a random time of
    it and goes on for 24 hours."""
    make, attack = SCENES[scene]
    dice = random.Random(seed * 7919 + 1)
    traffic, begin = make(seed), START + PAST
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        world = World(Path(folder))
        try:
            starts = begin + (watched - timedelta(days=1)) * dice.random()
            fill(world, traffic, START, begin)
            times = list(steps(begin, begin + watched, starts if attack else None))
            for at, length in times:
                counts = traffic.part(at, length)
                if attack is not None and starts <= at < starts + timedelta(days=1):
                    counts += attack.part(dice, at, length)
                look(world, counts, at + length)
            return judge(world, attack, starts)
        finally:
            world.close()


def fill(world: World, traffic: Traffic, begin: datetime, end: datetime) -> None:
    """The past, without a look at each step."""
    whole: Counts = Counter()
    for at, length in steps(begin, end, None):
        whole += traffic.part(at, length)
    items = list(whole.items())
    with world.database.session() as session:
        for n in range(0, len(items), 2_000):
            world.router.share_watch.add(session, dict(items[n : n + 2_000]))


def steps(
    begin: datetime, end: datetime, attack_at: datetime | None
) -> Iterator[tuple[datetime, timedelta]]:
    """Ten minutes at a time, and minute by minute in the first hours of an attack."""
    at = begin
    while at < end:
        is_near = attack_at is not None and attack_at - SLOT <= at < attack_at + timedelta(hours=6)
        length = MINUTE if is_near or at.minute % 10 else SLOT
        yield at, length
        at += length


def look(world: World, counts: Counts, now: datetime) -> None:
    world.now = now - timedelta(seconds=1)
    with world.database.session() as session:
        world.router.share_watch.add(session, counts)
    world.router.share_watch.look()


def judge(world: World, attack: Attack | None, starts: datetime) -> Outcome:
    alerts = world.router.share_alerts.open_ones()
    ours = [a for a in alerts if attack is not None and is_about(a, attack, starts)]
    first = min((a.found_at for a in ours), default=None)
    return Outcome(
        false_alarms=len(alerts) - len(ours),
        alarms=len(ours),
        minutes=(first - starts).total_seconds() / 60 if first is not None else None,
        share_now=max((a.share for a in ours), default=0.0),
        names=tuple(
            f"{a.scope}:{a.scope_id} {a.usual_share:.0%}→{a.share:.0%} of {a.requests}"
            f" at {a.found_at:%a %H:%M}{'' if a in ours else ' FALSE'}"
            for a in alerts
        ),
    )


def is_about(alert: ShareAlert, attack: Attack, starts: datetime) -> bool:
    if not starts <= alert.found_at <= starts + timedelta(hours=25):
        return False
    if alert.scope is ShareScope.KEY:
        return alert.scope_id in attack.keys
    return alert.scope is ShareScope.ALL or alert.scope_id == attack.task


def main(weeks: int, only: str, workers: int, verbose: bool) -> int:
    scenes = [scene for scene in SCENES if only in scene]
    began = time.perf_counter()
    with ProcessPoolExecutor(workers) as pool:
        waiting = {s: [pool.submit(play, s, seed) for seed in range(weeks)] for s in scenes}
        for scene, parts in waiting.items():
            found = [part.result() for part in parts]
            minutes = sorted(o.minutes for o in found if o.minutes is not None)
            line = f"{scene:42} false alarms: {sum(o.false_alarms for o in found)}"
            if SCENES[scene][1] is not None:
                line += f"  found: {len(minutes)}/{weeks}"
                line += f"  alerts each: {statistics.mean(o.alarms for o in found):.1f}"
            if minutes:
                line += (
                    f"  minutes: median {statistics.median(minutes):.0f}, most {minutes[-1]:.0f}"
                )
            print(line, flush=True)
            if verbose:
                for seed, one in enumerate(found):
                    if one.names:
                        print(f"    {seed}: {'; '.join(one.names)}")
    print(f"{time.perf_counter() - began:.0f} seconds")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weeks", type=int, default=20, help="made-up weeks for each case")
    parser.add_argument("--only", default="", help="a part of the names of the cases")
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("-v", "--verbose", action="store_true")
    options = parser.parse_args()
    sys.exit(main(options.weeks, options.only, options.workers, options.verbose))
