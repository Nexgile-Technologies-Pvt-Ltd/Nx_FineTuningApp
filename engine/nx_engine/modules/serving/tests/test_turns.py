"""#138: "One adapter gets all the traffic: the others still answer"."""

from __future__ import annotations

import asyncio

import pytest
from nx_engine.modules.serving.turns import Turns


async def settle() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


class Desk:
    def __init__(self, slots: int) -> None:
        self.turns = Turns(slots)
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
        turns = Turns(3, mixes=True)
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
