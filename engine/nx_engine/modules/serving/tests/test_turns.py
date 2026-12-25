"""#138: "One adapter gets all the traffic: the others still answer"."""

from __future__ import annotations

import asyncio

import pytest
from nx_engine.modules.serving.turns import GoneError, Place, TooLongError, Turns


async def settle() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


class Desk:
    def __init__(self, slots: int) -> None:
        self.turns = Turns(Place(slots))
        self.inside: list[str] = []
        self.order: list[str] = []
        self.gates: dict[int, asyncio.Event] = {}
        self.tasks: list[asyncio.Task[None]] = []

    def ask(self, who: str) -> int:
        number = len(self.tasks)
        self.gates[number] = asyncio.Event()

        async def request() -> None:
            async with self.turns.turn(who):
                assert set(self.inside) <= {who}, "two adapters at once"
                self.inside.append(who)
                self.order.append(who)
                try:
                    await self.gates[number].wait()
                finally:
                    self.inside.remove(who)

        self.tasks.append(asyncio.create_task(request()))
        return number

    async def end(self, number: int) -> None:
        self.gates[number].set()
        await settle()


def test_one_adapter_uses_all_slots_when_it_is_alone() -> None:
    async def main() -> None:
        desk = Desk(2)
        for _ in range(3):
            desk.ask("a")
        await settle()
        assert desk.inside == ["a", "a"]
        assert (desk.turns.running, desk.turns.waiting) == (2, 1)
        await desk.end(0)
        assert desk.inside == ["a", "a"]

    asyncio.run(main())


def test_steady_traffic_of_one_adapter_does_not_block_the_other() -> None:
    async def main() -> None:
        desk = Desk(2)
        for _ in range(20):
            desk.ask("a")
        await settle()
        desk.ask("b")
        for number in range(6):
            await desk.end(number)
        assert "b" in desk.order[:5]
        await desk.end(20)
        assert desk.inside == ["a", "a"], "then the first one goes on"

    asyncio.run(main())


def test_three_adapters_take_turns() -> None:
    async def main() -> None:
        desk = Desk(1)
        for who in ("a", "a", "a", "b", "b", "c"):
            desk.ask(who)
        await settle()
        for _ in range(6):
            await desk.end(next(n for n, t in enumerate(desk.tasks) if not desk.gates[n].is_set()))
        for gate in desk.gates.values():
            gate.set()
        await asyncio.gather(*desk.tasks)
        assert desk.order[0] == "a"
        assert set(desk.order[:3]) == {"a", "b", "c"}

    asyncio.run(main())


@pytest.mark.parametrize("inside", [False, True])
def test_a_caller_who_hangs_up_frees_the_place(inside: bool) -> None:
    async def main() -> None:
        desk = Desk(1)
        first, second = desk.ask("a"), desk.ask("b")
        third = desk.ask("a")
        await settle()
        desk.tasks[first if inside else second].cancel()
        await settle()
        await desk.end(first)
        await desk.end(second)
        await desk.end(third)
        await asyncio.wait(desk.tasks, timeout=1)
        assert all(task.done() for task in desk.tasks)
        assert (desk.turns.running, desk.turns.waiting) == (0, 0)

    asyncio.run(main())


def test_a_server_that_mixes_adapters_starts_them_together() -> None:
    async def main() -> None:
        turns = Turns(Place(3, mixes=True))
        order: list[str] = []
        gates = [asyncio.Event() for _ in range(7)]

        async def request(number: int, who: str) -> None:
            async with turns.turn(who):
                order.append(who)
                await gates[number].wait()

        asked = enumerate(["a", "a", "b", "a", "a", "a", "c"])
        tasks = [asyncio.create_task(request(*one)) for one in asked]
        await settle()
        assert order == ["a", "a", "b"], "b does not wait until a has finished"
        for gate in gates[:2]:
            gate.set()
            await settle()
        assert "c" in order[3:], "c does not wait for all of a"
        for gate in gates:
            gate.set()
        await asyncio.gather(*tasks)

    asyncio.run(main())


def test_a_question_goes_to_the_server_with_the_most_room() -> None:
    async def main() -> None:
        first, second = Place(2), Place(4)
        turns = Turns(first, second)
        gates = [asyncio.Event() for _ in range(7)]

        async def request(number: int) -> None:
            async with turns.turn(None, is_live=True):
                await gates[number].wait()

        tasks = [asyncio.create_task(request(number)) for number in range(7)]
        await settle()
        assert (first.running, second.running, turns.waiting) == (2, 4, 1)
        for gate in gates:
            gate.set()
        await asyncio.gather(*tasks)
        assert (first.running, second.running) == (0, 0)

    asyncio.run(main())


def test_a_new_server_takes_those_that_wait() -> None:
    async def main() -> None:
        old, new, last = Place(1), Place(2), Place(1)
        turns = Turns(old)
        gates = [asyncio.Event() for _ in range(4)]
        got: list[Place] = []

        async def request(number: int) -> None:
            async with turns.turn("a") as place:
                got.append(place)
                await gates[number].wait()

        tasks = [asyncio.create_task(request(number)) for number in range(4)]
        await settle()
        assert got == [old]
        turns.change((old, new))
        turns.go_on()
        await settle()
        assert got == [old, new, new]
        turns.change((last,))  # Both are replaced. What runs there ends there.
        turns.go_on()
        await settle()
        assert got == [old, new, new, last]
        assert (old.running, new.running, turns.running) == (1, 2, 1)
        for gate in gates:
            gate.set()
        await asyncio.gather(*tasks)
        assert (old.running, new.running, last.running) == (0, 0, 0)

    asyncio.run(main())


def test_only_a_server_that_has_the_adapter_gets_its_questions() -> None:
    async def main() -> None:
        old, new = Place(1), Place(1)
        old.adapters, new.adapters = frozenset({"a"}), frozenset({"a", "b"})
        turns = Turns(old, new)
        async with turns.turn("b") as one, turns.turn("a") as other:
            assert (one, other) == (new, old)
            assert turns.any("b") is new
        turns.change((old,))
        assert turns.any("b") is None

    asyncio.run(main())


def test_without_a_server_nobody_keeps_waiting_there() -> None:
    async def main() -> None:
        only = Place(1)
        turns = Turns(only)

        async def request() -> None:
            async with turns.turn(None):
                await asyncio.sleep(10)

        running, waiting = asyncio.create_task(request()), asyncio.create_task(request())
        await settle()
        turns.change(())
        turns.go_on()
        with pytest.raises(GoneError):
            await waiting
        assert not running.done(), "what runs may finish"
        running.cancel()
        await asyncio.wait((running,))
        assert only.running == 0

    asyncio.run(main())


def test_waiting_has_an_end_when_somebody_says_so() -> None:
    async def main() -> None:
        turns = Turns(Place(1))
        async with turns.turn(None):
            with pytest.raises(TooLongError):
                async with turns.turn(None, most_wait=0.01):
                    pass
            assert turns.waiting == 0
        async with turns.turn(None, most_wait=0.01):
            pass

    asyncio.run(main())


def test_the_signals_count_only_real_users() -> None:
    async def main() -> None:
        now = [100.0]
        turns = Turns(Place(1), clock=lambda: now[0])
        turns.answered(0.4)
        now[0] = 150.0
        turns.answered(0.6)

        async def request(is_live: bool) -> None:
            async with turns.turn(None, is_live=is_live):
                await asyncio.sleep(10)

        tasks = [asyncio.create_task(request(is_live)) for is_live in (True, True, False)]
        await settle()
        now[0] = 163.0
        signals = turns.signals(60)
        assert (signals.waiting, signals.running, signals.slots) == (1, 1, 1)
        # The first answer is older than a minute. The one that waits counts with 13 seconds.
        assert signals.first_words == (0.6, 13.0)
        for task in tasks:
            task.cancel()
        await asyncio.wait(tasks)

    asyncio.run(main())
