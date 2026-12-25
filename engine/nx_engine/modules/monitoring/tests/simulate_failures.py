"""How long until the app steps back from a version that fails, and how often does it do so without
a reason?

    uv run python -m nx_engine.modules.monitoring.tests.simulate_failures

The first table plays the whole service on made-up requests. The second one asks only the rule,
on made-up counts, because it needs many quiet days. The results are in docs/decisions/E18.4.md.
"""

from __future__ import annotations

import random
import tempfile
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from datetime import timedelta
from pathlib import Path
from statistics import median

from nx_engine.contracts.monitoring import StepBackRules
from nx_engine.fakes.registry import LIVE_VERSION_ID
from nx_engine.modules.monitoring.failures import Figures, by_errors

from .road import LOOK, Road
from .support import NOON, World

FAILED = "router.model_failed"
ROUNDS = 12


def minutes_until_the_step(share: float, a_minute: float, round_: int) -> float | None:
    with tempfile.TemporaryDirectory() as folder:
        world = World(Path(folder) / "test.db")
        road = Road(world, a_minute=a_minute, dice=random.Random(f"{share}{a_minute}{round_}"))
        road.drive(10)
        road.bad[LIVE_VERSION_ID] = (share, FAILED)
        took = road.drive(60, until=lambda: road.watch().open)
        world.database.close()
        return took if road.watch().open is not None else None


def planted(share: float, a_minute: float) -> str:
    found = [minutes_until_the_step(share, a_minute, number) for number in range(ROUNDS)]
    took = sorted(it for it in found if it is not None)
    if len(took) < ROUNDS:
        return (
            f"| {share:.0%} | {a_minute:g} | in {len(took)} of {ROUNDS} rounds within an hour | |"
        )
    return f"| {share:.0%} | {a_minute:g} | {median(took):.1f} | {took[-1]:.1f} |"


def quiet_days(
    share: float, a_minute: float, days: int, *, breaks_a_day: float = 0, break_seconds: int = 0
) -> str:
    """Single errors by chance, and breaks in which everything fails."""
    dice = random.Random(f"{share}{a_minute}{break_seconds}")
    rules = StepBackRules()
    size = rules.minutes * 60 // LOOK
    window: deque[tuple[int, int]] = deque([(0, 0)] * size, maxlen=size)
    a_look = a_minute * LOOK / 60
    alarms, fails_for = 0, 0
    for _ in range(days * 24 * 3600 // LOOK):
        if fails_for <= 0 and dice.random() < breaks_a_day * LOOK / 86400:
            fails_for = break_seconds
        now_failing = 1.0 if fails_for > 0 else share
        fails_for -= LOOK
        count = int(a_look) + (dice.random() < a_look % 1)
        failed = sum(dice.random() < now_failing for _ in range(count))
        window.append((count - failed, failed))
        # Below the limit the rule never says yes, so most looks need no more than this.
        if sum(it[1] for it in window) <= rules.most_errors * sum(sum(it) for it in window):
            continue
        third = list(window)[-(size // 3) :]
        if by_errors(rules, _figures(list(window)), _figures(third)) is not None:
            alarms += 1
            window.extend([(0, 0)] * size)
    kind = f"{share:.0%} errors"
    if breaks_a_day:
        kind += f", and {breaks_a_day:g} breaks a day of {break_seconds} seconds"
    return f"| {kind} | {a_minute:g} | {days} | {alarms} |"


def _figures(looks: list[tuple[int, int]]) -> Figures:
    moments = [NOON + timedelta(seconds=LOOK * n) for n, it in enumerate(looks) if it[1]]
    return Figures(
        since=NOON,
        until=NOON + timedelta(seconds=LOOK * len(looks)),
        answered=sum(it[0] for it in looks),
        codes={FAILED: sum(it[1] for it in looks)},
        first_failure=min(moments, default=None),
        last_failure=max(moments, default=None),
    )


def main() -> None:
    with ProcessPoolExecutor() as pool:
        steps = [
            pool.submit(planted, share, a_minute)
            for share in (1.0, 0.7, 0.5, 0.35)
            for a_minute in (3, 10, 60)
        ]
        quiet = [
            pool.submit(quiet_days, share, a_minute, 180)
            for share in (0.02, 0.1, 0.2, 0.25)
            for a_minute in (3, 30)
        ]
        quiet += [
            pool.submit(quiet_days, 0.02, 30, 180, breaks_a_day=10, break_seconds=seconds)
            for seconds in (30, 60, 90)
        ]
    print("| Requests that fail | A minute | Minutes until the step (half) | At most |")
    print("| --- | --- | --- | --- |")
    print("\n".join(it.result() for it in steps))
    print("\n| No reason to step back | A minute | Days | Steps back |")
    print("| --- | --- | --- | --- |")
    print("\n".join(it.result() for it in quiet))


if __name__ == "__main__":
    main()
