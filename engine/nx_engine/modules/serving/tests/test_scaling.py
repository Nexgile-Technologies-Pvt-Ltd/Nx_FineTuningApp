"""When a model gets one more server and when it gives one back, with made-up loads and a clock
that is set by hand. `test_copies.py` has the same with real programs."""

from __future__ import annotations

import heapq
import math
import random
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

import pytest
from nx_engine.modules.serving.scaling import Judge, Need, Pace, Wish, p95, seconds_text, together
from nx_engine.modules.serving.turns import Signals

PACE = Pace()
UP_TO_THREE = Wish(least=1, most=3, limit_seconds=2.0)
CALM = Signals(waiting=0, running=2, slots=16)
BUSY = Signals(waiting=3, running=16, slots=16)


class Watched:
    def __init__(self, wish: Wish = UP_TO_THREE) -> None:
        self.judge, self.wish, self.now = Judge(PACE), wish, 1000.0

    def look(self, signals: Signals, seconds: float, servers: int = 1) -> tuple[Need, str]:
        """The same picture for so long. Returns the first verdict that asks for a change."""
        until = self.now + seconds
        while self.now < until:
            self.now += 1
            verdict = self.judge.look(self.now, signals, servers, self.wish)
            if verdict.need in (Need.MORE, Need.FEWER):
                return verdict.need, verdict.why
        return Need.NOTHING, ""


def test_questions_that_wait_without_a_break_are_a_sign() -> None:
    it = Watched()
    assert it.look(BUSY, 9)[0] is Need.NOTHING
    assert it.look(CALM, 1)[0] is Need.NOTHING
    assert it.look(BUSY, 9)[0] is Need.NOTHING, "a few at the same moment are no reason"
    assert it.look(BUSY, 5) == (
        Need.MORE,
        "Questions waited for a free place for 10 seconds without a break.",
    )


def test_slow_first_words_are_a_sign_before_the_limit_is_reached() -> None:
    it = Watched()
    fast = Signals(waiting=0, running=2, slots=16, first_words=[0.9] * 100)
    slow = Signals(waiting=0, running=2, slots=16, first_words=[0.2] * 94 + [1.1] * 6)
    few = Signals(waiting=0, running=2, slots=16, first_words=[9.0] * 4)
    assert it.look(fast, 100)[0] is Need.NOTHING
    assert it.look(few, 100)[0] is Need.NOTHING, "four answers say nothing about 95 of 100"
    need, why = it.look(slow, 1)
    assert need is Need.MORE
    assert "after 1.1 seconds or less. The limit is 2.0 seconds" in why
    assert Watched(Wish(most=3)).look(slow, 100)[0] is Need.NOTHING, "nobody has set a limit"


def test_servers_that_are_nearly_full_are_a_sign() -> None:
    it = Watched()
    full = Signals(waiting=0, running=13, slots=16)
    assert it.look(full, 50)[0] is Need.NOTHING
    need, why = it.look(full, 15)
    assert (need, why[:30]) == (Need.MORE, "81% of the places were taken i")


def test_a_load_that_jumps_up_and_down_changes_nothing_all_the_time() -> None:
    """For six hours, ten busy minutes follow nine quiet ones."""
    it, servers, changes = Watched(), 1, []
    until = it.now + 6 * 3600
    while it.now < until:
        it.now += 1
        is_busy = it.now % (19 * 60) < 10 * 60
        signals = (
            Signals(waiting=0 if servers > 1 else 3, running=20, slots=16 * servers)
            if is_busy
            else Signals(waiting=0, running=2, slots=16 * servers)
        )
        verdict = it.judge.look(it.now, signals, servers, it.wish)
        if verdict.need in (Need.MORE, Need.FEWER):
            servers += 1 if verdict.need is Need.MORE else -1
            it.judge.rest(it.now, PACE.after_change)
            changes.append(verdict.need)
    assert changes == [Need.MORE]


def test_one_goes_after_ten_quiet_minutes() -> None:
    it = Watched()
    assert it.look(CALM, 3600, servers=1)[0] is Need.NOTHING, "never fewer than the least"
    it = Watched()
    calm = Signals(waiting=0, running=8, slots=32)
    assert it.look(calm, 595, servers=2)[0] is Need.NOTHING
    assert it.look(calm, 10, servers=2) == (
        Need.FEWER,
        "The other servers were enough for 10 minutes.",
    )
    fuller = Signals(waiting=0, running=9, slots=32)
    assert Watched().look(fuller, 3600, servers=2)[0] is Need.NOTHING, "one alone would be full"


def test_after_a_change_the_figures_get_time() -> None:
    it = Watched(Wish(least=2, most=3))
    assert it.look(CALM, 1)[1] == "This model should have at least 2 servers."
    it.judge.rest(it.now, 60, for_all=False)
    assert it.look(CALM, 1)[0] is Need.MORE, "the least does not wait for the figures"
    it.judge.rest(it.now, 60)
    assert it.look(CALM, 59)[0] is Need.NOTHING
    assert it.look(CALM, 5)[0] is Need.MORE


def test_the_largest_number_was_lowered() -> None:
    assert Watched(Wish(most=1)).look(BUSY, 1, servers=2)[0] is Need.FEWER


def test_lines_that_share_their_servers() -> None:
    assert together([]) is None
    one, other = Wish(least=1, most=4, limit_seconds=3), Wish(least=2, most=2)
    assert together([one, other]) == Wish(least=2, most=4, limit_seconds=3)
    assert together([one, Wish(limit_seconds=1)]) == Wish(least=1, most=4, limit_seconds=1)


def test_p95_is_a_value_that_was_measured() -> None:
    assert p95([]) is None
    assert p95([3.0, 1.0, 2.0]) == 3.0
    assert p95([float(n) for n in range(1, 101)]) == 95.0
    assert [seconds_text(n) for n in (0.25, 1, 2, 60)] == [
        "0.2 seconds",
        "1 second",
        "2.0 seconds",
        "60 seconds",
    ]


# --- a load test with stated values (the first acceptance criterion) ---


@dataclass
class Load:
    """Made up. One server has 16 places, and an answer holds one for 4 seconds, so it can answer
    4 questions a second. The first word comes 0.2 seconds after a question got its place."""

    rate: Callable[[float], float]
    """Questions a second, at each time."""
    loading: float = 120.0
    slots: int = 16
    answer: float = 4.0
    first_word: float = 0.2
    limit: float = 2.0
    most: int = 3
    seed: int | None = None
    """None: the questions come evenly. Else at random, as from people."""
    worst: float = 0.0
    """The largest p95 of any minute."""
    ready_at: list[float] = field(default_factory=list)
    over_at: float | None = None
    """When p95 was over the limit for the first time."""
    share_over: float = 0.0
    """The part of the time in which it was."""

    def run(self, seconds: float) -> Load:
        dice = random.Random(self.seed)
        judge, servers, coming = Judge(PACE), 1, math.inf
        waiting: deque[float] = deque()
        running: list[float] = []
        times: deque[tuple[float, float]] = deque()
        arrives, step = 0.0, 0.05
        for tick in range(int(seconds / step)):
            now = tick * step
            while arrives <= now:
                waiting.append(arrives)
                rate = self.rate(now)
                arrives += 1 / rate if self.seed is None else dice.expovariate(rate)
            while running and running[0] <= now:
                heapq.heappop(running)
            if now >= coming:
                servers, coming = servers + 1, math.inf
                self.ready_at.append(now)
                judge.rest(now, PACE.after_change)
            while waiting and len(running) < servers * self.slots:
                times.append((now, now - waiting.popleft() + self.first_word))
                heapq.heappush(running, now + self.answer)
            while times and now - times[0][0] > PACE.window:
                times.popleft()
            if tick % 5:  # The app looks four times a second.
                continue
            words = [took for _, took in times] + [now - since for since in waiting]
            slowest = p95(words, 20) or 0.0
            self.worst = max(self.worst, slowest)
            if slowest > self.limit:
                self.over_at = now if self.over_at is None else self.over_at
                self.share_over += 5 * step / seconds
            signals = Signals(
                waiting=len(waiting),
                running=len(running),
                slots=servers * self.slots,
                first_words=words,
            )
            wish = Wish(most=self.most, limit_seconds=self.limit)
            verdict = judge.look(now, signals, servers, wish)
            if verdict.need is Need.MORE and coming == math.inf and servers < self.most:
                coming = now + self.loading
        return self


def rises(seconds: float) -> float:
    """From 2 to 6 questions a second within 30 minutes, and then it stays."""
    return 2 + 4 * min(1.0, seconds / 1800)


def test_a_rise_in_load_adds_a_copy_before_p95_passes_the_limit() -> None:
    """One server can answer 4 questions a second. The rise passes that after 15 minutes. A copy
    needs 2 minutes to load, and the limit is 2 seconds."""
    alone, scaled = Load(rises, most=1).run(2700), Load(rises).run(2700)
    assert alone.over_at is not None, "without a copy, p95 passes the limit"
    assert scaled.over_at is None
    assert scaled.ready_at[0] < 900 < alone.over_at
    print(f"alone: over the limit after {alone.over_at:.0f} s, at the end {alone.worst:.0f} s")
    print(f"with copies: ready after {scaled.ready_at} s, p95 at most {scaled.worst:.1f} s")


@pytest.mark.parametrize("seed", range(1, 6))
def test_the_same_with_questions_that_come_at_random(seed: int) -> None:
    """Many can come at the same moment by chance. No copy can be there so fast, so p95 may pass
    the limit for a moment before the first one is ready."""
    alone, scaled = Load(rises, most=1, seed=seed).run(2700), Load(rises, seed=seed).run(2700)
    print(f"over the limit: {alone.share_over:.0%} alone, {scaled.share_over:.1%} with copies")
    assert alone.share_over > 0.5
    assert scaled.share_over < 0.05, "a chance queue is in the p95 of one minute"
    assert scaled.worst < 1.5 * scaled.limit


def test_a_jump_in_load_that_no_copy_can_be_fast_enough_for() -> None:
    """Twice as many questions as one server can answer, from one second to the next. Questions
    then wait too long until the copy is there. This is what the fallback is for."""
    jump = Load(lambda seconds: 2 if seconds < 600 else 8).run(1800)
    assert jump.over_at is not None
    assert 600 < jump.over_at < jump.ready_at[0] < 600 + 10 + 120 + 2
