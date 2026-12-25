"""How long until a planted change is found, and how often a quiet year gives a false alarm?

    uv run python -m nx_engine.modules.monitoring.tests.simulate

It uses the same functions and numbers as the app, on made-up traffic: a start of seven days,
then a change on one day, and a look at the last seven days on every day after it. The results
are in docs/decisions/E18.2.md.
"""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Callable, Sequence
from statistics import quantiles

from nx_engine.contracts.monitoring import InputKind
from nx_engine.modules.monitoring import traffic
from nx_engine.modules.monitoring.judge import Share, difference
from nx_engine.modules.monitoring.traffic import Profile

WEEK, YEAR = 7, 365
type Look = Callable[[Sequence[Counter[str]], Sequence[Counter[str]]], bool]


def fell(now: Sequence[Counter[str]], start: Sequence[Counter[str]]) -> bool:
    counts, begin = sum(now, Counter()), sum(start, Counter())
    change, _, high = difference(
        Share.of(counts["good"], counts.total(), z=traffic.Z_QUALITY),
        Share.of(begin["good"], begin.total(), z=traffic.Z_QUALITY),
    )
    return high < 0 and change <= -traffic.MIN_DROP


def moved(now: Sequence[Counter[str]], start: Sequence[Counter[str]]) -> bool:
    def profile(days: Sequence[Counter[str]]) -> Profile:
        counts = sum(days, Counter())
        return Profile(requests=counts.total(), counts={InputKind.TASK: counts})

    return bool(traffic.moves(profile(now), profile(start)))


def day(dice: random.Random, a_day: int, shares: dict[str, float]) -> Counter[str]:
    return Counter(dice.choices(list(shares), weights=list(shares.values()), k=a_day))


def first_day(
    look: Look,
    dice: random.Random,
    a_day: int,
    before: dict[str, float],
    after: dict[str, float],
    days: int,
) -> int | None:
    """The day after the change on which it was found. The first one is day 1."""
    window = start = [day(dice, a_day, before) for _ in range(WEEK)]
    for number in range(1, days + 1):
        window = [*window[1:], day(dice, a_day, after)]
        if look(window, start):
            return number
    return None


def report(
    name: str,
    look: Look,
    a_day: int,
    before: dict[str, float],
    after: dict[str, float],
    *,
    rounds: int = 200,
) -> str:
    dice = random.Random(f"{name}{a_day}")
    found = [first_day(look, dice, a_day, before, after, 28) for _ in range(rounds)]
    days = sorted(it for it in found if it is not None)
    if len(days) < rounds / 2:
        return f"| {name} | {a_day} | in {len(days) / rounds:.0%} of the rounds only | |"
    slow = quantiles(days, n=10)[-1]
    return f"| {name} | {a_day} | {days[len(days) // 2]} | {slow:.0f} ({len(days) / rounds:.0%}) |"


def false_alarms(
    name: str, look: Look, a_day: int, usual: dict[str, float], *, rounds: int = 60
) -> str:
    dice = random.Random(f"quiet {name}{a_day}")
    alarms = sum(
        first_day(look, dice, a_day, usual, usual, YEAR) is not None for _ in range(rounds)
    )
    return f"| {name} | {a_day} | {alarms} of {rounds} |"


def quality(share: float) -> dict[str, float]:
    return {"good": share, "bad": 1 - share}


def with_new_task(share: float) -> dict[str, float]:
    return {"a": 0.7 * (1 - share), "b": 0.3 * (1 - share), "new": share}


def main() -> None:
    print("| Planted change | A day | Found on day (half) | Found by day (90% of those found) |")
    print("| --- | --- | --- | --- |")
    for a_day in (10, 20, 40):
        for to in (0.75, 0.70, 0.60):
            name = f"Good answers fall from 85% to {to:.0%}"
            print(report(name, fell, a_day, quality(0.85), quality(to)))
    for a_day in (20, 200, 1000):
        for share in (0.15, 0.30):
            name = f"A new task takes {share:.0%} of the requests"
            print(report(name, moved, a_day, with_new_task(0), with_new_task(share), rounds=100))
    print("\n| A year without a change | A day | Years with a false alarm |")
    print("| --- | --- | --- |")
    for a_day in (20, 40):
        print(false_alarms("Quality, 85% good", fell, a_day, quality(0.85)))
    for a_day in (20, 200):
        print(false_alarms("Tasks, 70% and 30%", moved, a_day, with_new_task(0)))


if __name__ == "__main__":
    main()
