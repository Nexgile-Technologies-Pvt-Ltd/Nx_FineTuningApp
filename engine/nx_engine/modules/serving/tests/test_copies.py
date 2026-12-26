"""Several servers for one model, each on a GPU of its own. The GPUs are made up and the servers
are stand-ins. The processes, the connections and the times are real."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.compute import Gpu
from nx_engine.contracts.cost import THIS_COMPUTER, GpuTime
from nx_engine.contracts.serving import Endpoint, EndpointState, Engine, ModelRef, Purpose
from nx_engine.core.db import Database
from nx_engine.core.types import utc_now
from nx_engine.modules.serving import vllm
from nx_engine.modules.serving.copies import Blocked, BlockedBy, Change, ChangeKind
from nx_engine.modules.serving.gpu_time import Meter
from nx_engine.modules.serving.scaling import Pace, Wish, p95

from .support import BASE, World, eventually

CHAT, LIVE = Purpose.TEST_CHAT, Purpose.PRODUCTION
FAST = Pace(
    window=2.0,
    waiting=0.3,
    after_change=1.0,
    quiet=1.5,
    after_trouble=1.0,
)
"""As in the app, only faster."""


class Rules:
    def __init__(self) -> None:
        self.wishes: Wish | None = None
        self.refuses: Blocked | None = None
        self.changes: list[Change] = []
        self.asked: list[tuple[tuple[str, ...], str]] = []

    def wish(self, line_ids: Sequence[str]) -> Wish | None:
        return self.wishes

    def may_spend(self, line_ids: Sequence[str], gpu: Gpu) -> Blocked | None:
        self.asked.append((tuple(line_ids), gpu.id))
        return self.refuses

    def happened(self, line_ids: Sequence[str], change: Change) -> None:
        self.changes.append(change)

    @property
    def kinds(self) -> list[ChangeKind]:
        return [change.kind for change in self.changes]


class Copied(World):
    """A computer with three GPUs of one type, and a live version."""

    def __init__(self, database: Database, folder: Path, says: str = "I am live") -> None:
        self.rules = Rules()
        self.ledger: list[GpuTime] = []
        self.meter = Meter(self.ledger.append, lambda gpu: "sample-gpu", utc_now, every=60)
        super().__init__(
            database, folder, engine=Engine.VLLM, rules=self.rules, pace=FAST, meter=self.meter
        )
        self.set_gpus(3)
        version = self.adapter(says)
        self.registry.allow(version.id)
        self.live = self.ready(self.controller.start(ModelRef.version(version.id), LIVE))
        self.line_id = version.line_id

    def gpu_of(self, answer_to: Endpoint | None = None) -> str:
        """Which server answers now."""
        return str(self.ask(answer_to or self.live).json()["gpu"])

    def flood(self, seconds: float, at_once: int, text: str = "write 0 0.1") -> Flood:
        return Flood(self, self.live, seconds, at_once, text)

    def servers_now(self) -> int:
        return self.controller.get(self.live.id).servers


class Flood:
    """So many callers who ask again as soon as they have an answer."""

    def __init__(
        self, world: Copied, endpoint: Endpoint, seconds: float, at_once: int, text: str
    ) -> None:
        self.statuses: list[int] = []
        self.gpus: list[str] = []
        until = time.monotonic() + seconds

        def ask() -> None:
            while time.monotonic() < until:
                answer = world.ask(endpoint, text)
                self.statuses.append(answer.status_code)
                if answer.status_code == 200:
                    self.gpus.append(answer.json()["gpu"])

        self.threads = [threading.Thread(target=ask) for _ in range(at_once)]
        for thread in self.threads:
            thread.start()

    def join(self) -> Flood:
        for thread in self.threads:
            thread.join(30)
        return self


@pytest.fixture
def world(workspace: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Copied]:
    monkeypatch.setattr(vllm, "AT_ONCE", 2)
    made = Copied(workspace, tmp_path)
    yield made
    made.close()


def test_nobody_has_asked_for_more(world: Copied) -> None:
    world.flood(1.5, at_once=6).join()
    assert (world.started(), world.rules.changes) == (1, [])


def test_one_more_under_load_and_one_less_after_it(world: Copied) -> None:
    world.rules.wishes = Wish(least=1, most=2)
    flood = world.flood(4, at_once=6).join()
    assert set(flood.statuses) == {200}
    assert set(flood.gpus) == {"GPU-sample-0", "GPU-sample-1"}
    added = world.rules.changes[0]
    assert (added.kind, added.servers, added.gpu) == (ChangeKind.ADDED, 2, "Sample GPU 24 GB")
    assert "Questions waited" in added.why
    assert world.rules.asked == [((world.line_id,), "GPU-sample-1")]
    eventually(lambda: ChangeKind.REMOVED in world.rules.kinds)
    eventually(lambda: len(world.servers()) == 1)
    assert world.controller.get(world.live.id).state is EndpointState.READY
    assert world.gpu_of() == "GPU-sample-0"
    # Nothing happens after that. Production never goes to zero.
    time.sleep(2)
    assert (world.servers_now(), len(world.servers())) == (1, 1)


def test_no_gpu_is_free(world: Copied) -> None:
    """Another program has the memory of the others."""
    machine = world.compute.machine
    full = [replace(gpu, memory_free_bytes=gpu.memory_free_bytes // 2) for gpu in machine.gpus[1:]]  # type: ignore[operator]
    world.compute.machine = replace(machine, gpus=(machine.gpus[0], *full))
    world.rules.wishes = Wish(most=3, limit_seconds=0.5)
    flood = world.flood(2.5, at_once=20).join()
    # The gateway sees 429 with a time that is longer than it waits, and asks the next model.
    assert set(flood.statuses) == {200, 429}
    (told,) = [it for it in world.rules.changes if it.kind is ChangeKind.BLOCKED]
    assert told.blocked
    assert told.blocked.by is BlockedBy.NO_GPU
    assert told.blocked.reason == "No other GPU of this computer is free."
    assert (world.started(), world.servers_now()) == (1, 1)
    eventually(lambda: world.rules.kinds[-1] is ChangeKind.ENOUGH)


def test_a_question_that_waits_too_long(world: Copied) -> None:
    world.rules.wishes = Wish(limit_seconds=0.3)
    eventually(lambda: world.controller._members[world.live.id].entrance.most_wait == 0.3)
    flood = world.flood(0.5, at_once=2, text="write 0 1")
    time.sleep(0.2)
    before = time.monotonic()
    answer = world.ask(world.live)
    assert 0.2 < time.monotonic() - before < 0.9
    assert (answer.status_code, answer.headers["retry-after"]) == (429, "30")
    error = answer.json()["error"]
    assert (error["code"], error["type"]) == ("serving.busy", "rate_limit_error")
    flood.join()
    assert world.said(world.live) == "I am live"


def test_the_budget_is_reached(world: Copied) -> None:
    world.rules.wishes = Wish(most=3)
    world.rules.refuses = Blocked(
        by=BlockedBy.BUDGET, reason="The budget is used up.", next_step="Raise it."
    )
    world.flood(2, at_once=6).join()
    assert world.rules.kinds[0] is ChangeKind.BLOCKED
    assert world.rules.changes[0].blocked == world.rules.refuses
    assert world.started() == 1
    assert world.said(world.live) == "I am live"


def test_a_copy_that_falls_over(world: Copied) -> None:
    world.rules.wishes = Wish(least=2, most=2)
    eventually(lambda: world.servers_now() == 2)
    copy = world.controller._groups[next(iter(world.controller._groups))].copies.ready[0]
    assert copy.server
    copy.server._program.end()
    eventually(lambda: ChangeKind.LOST in world.rules.kinds)
    assert world.controller.get(world.live.id).state is EndpointState.READY
    assert world.said(world.live) == "I am live"
    eventually(lambda: world.servers_now() == 2)  # After a while it tries again.
    assert world.controller.get(world.live.id).restarts == 0


def test_the_first_server_falls_over_and_a_copy_goes_on(world: Copied) -> None:
    world.rules.wishes = Wish(least=2, most=2)
    eventually(lambda: world.servers_now() == 2)
    group = next(iter(world.controller._groups.values()))
    assert group.server
    group.server._program.end()
    answers = [world.ask(world.live).status_code for _ in range(5)]
    assert answers == [200] * 5
    eventually(lambda: world.servers_now() == 2)
    assert world.controller.get(world.live.id).restarts == 0
    # The one that the user has chosen is for training runs too, so the new copy leaves it.
    assert group.gpu_ids == {"GPU-sample-1", "GPU-sample-2"}


def test_a_copy_that_does_not_start(world: Copied, monkeypatch: pytest.MonkeyPatch) -> None:
    start: Callable[..., Any] = world.compute.start_program

    def fail(*args: Any, environment: dict[str, str], **more: Any) -> Any:
        broken = environment.get("CUDA_VISIBLE_DEVICES") == "GPU-sample-1"
        args = (*args[:2], ["-c", "exit(1)"]) if broken else args
        if broken:
            world.compute.commands["python"] = ["false"]
        try:
            return start(*args, environment=environment, **more)
        finally:
            world.compute.commands["python"] = kept

    kept = world.compute.commands["python"]
    monkeypatch.setattr(world.compute, "start_program", fail)
    world.rules.wishes = Wish(least=2, most=2)
    eventually(lambda: ChangeKind.BLOCKED in world.rules.kinds)
    blocked = world.rules.changes[0].blocked
    assert blocked
    assert blocked.by is BlockedBy.FAILED
    assert world.said(world.live) == "I am live"


def test_a_new_adapter_reaches_every_server(world: Copied) -> None:
    world.rules.wishes = Wish(least=2, most=2)
    eventually(lambda: world.servers_now() == 2)
    second = world.adapter("I am the second")
    chat = world.ready(world.controller.start(ModelRef.version(second.id), CHAT))
    assert world.said(chat) == "I am the second"
    group = next(iter(world.controller._groups.values()))
    eventually(lambda: len({server.adapters for server in group.servers}) == 1)
    seen = set()
    for _ in range(3):  # Two at once, so that both servers get one.
        threads = [
            threading.Thread(target=lambda: seen.add(world.ask(chat, "write 0.1 0").json()["gpu"]))
            for _ in range(2)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
    assert seen == {"GPU-sample-0", "GPU-sample-1"}
    assert world.started() == 2


def test_closing_the_app_while_a_copy_loads(
    workspace: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = Copied(workspace, tmp_path, says="loads slowly")
    world.rules.wishes = Wish(least=2, most=2)
    eventually(lambda: world.started() == 2)
    world.close()
    assert world.servers() == []
    assert world.processes.from_before() == []


def test_taking_the_line_down_ends_every_server(world: Copied) -> None:
    world.rules.wishes = Wish(least=3, most=3)
    eventually(lambda: world.servers_now() == 3)
    world.controller.stop(world.live.id)
    assert world.servers() == []


def test_fewer_are_allowed_now(world: Copied) -> None:
    world.rules.wishes = Wish(least=2, most=2)
    eventually(lambda: world.servers_now() == 2)
    world.rules.wishes = None  # Somebody took the setting back.
    eventually(lambda: world.servers_now() == 1)
    eventually(lambda: len(world.servers()) == 1)


# --- the load test with stated values, in real time ---


TRIES = 3
"""A busy computer can need seconds to start the program of the second server, and the questions
wait meanwhile. That says something about the computer, so such a test may try again."""


@pytest.mark.slow
@pytest.mark.timeout(240)
@pytest.mark.parametrize("most", [1, 2])
def test_a_rise_in_load(
    workspace: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, most: int
) -> None:
    """One server writes 2 answers at once, each for 0.2 seconds: 10 a second. The load rises from
    4 to 16 a second within 12 seconds and stays there for 6. A copy needs more than a second to
    load. The limit for the first word is 1 second."""
    monkeypatch.setattr(vllm, "AT_ONCE", 2)
    limit = 1.0
    if most == 1:
        slowest, refused, _ = _rise(workspace, tmp_path, most, limit)
        assert slowest >= limit
        assert refused > 0
        return
    for attempt in range(TRIES):
        slowest, refused, kinds = _rise(workspace, tmp_path / str(attempt), most, limit)
        assert kinds[0] is ChangeKind.ADDED
        if slowest < limit and refused == 0:
            return
    pytest.fail(f"The slowest first word took {slowest:.2f} s, and {refused} were turned away.")


def _rise(
    workspace: Database, folder: Path, most: int, limit: float
) -> tuple[float, int, list[ChangeKind]]:
    """The highest p95 of the first word within two seconds, the questions that were turned away,
    and what the app did."""
    folder.mkdir(exist_ok=True)
    world = Copied(workspace, folder, says="loads slowly")
    firsts: list[tuple[float, float, int]] = []
    lock = threading.Lock()
    try:
        world.rules.wishes = Wish(most=most, limit_seconds=limit)
        begin = time.monotonic()

        def ask() -> None:
            asked = time.monotonic()
            now = world.controller.get(world.live.id)
            body = {"messages": [{"role": "user", "content": "write 0.1 0.1"}], "stream": True}
            headers = {"Authorization": f"Bearer {now.api_key}"}
            url = f"{now.base_url}/chat/completions"
            with world.http.stream("POST", url, json=body, headers=headers) as answer:
                status = answer.status_code
                lines = answer.iter_lines()
                next(lines, None)
                took = time.monotonic() - asked
                for _ in lines:
                    pass
            with lock:
                firsts.append((asked - begin, took, status))

        threads = []
        due = 0.0
        while due < 18:
            time.sleep(max(0.0, begin + due - time.monotonic()))
            threads.append(threading.Thread(target=ask))
            threads[-1].start()
            due += 1 / (4 + 12 * min(1.0, due / 12))
        for thread in threads:
            thread.join(30)
    finally:
        world.close()
    seconds = [
        p95([took for at, took, _ in firsts if start <= at < start + 2], 5) or 0
        for start in range(18 - 1)
    ]
    refused = sum(status == 429 for _, _, status in firsts)
    print(json.dumps({"most": most, "p95": [round(s, 2) for s in seconds], "refused": refused}))
    return max(seconds), refused, list(world.rules.kinds)


# --- models for tests ---


def test_a_model_that_nobody_uses_sleeps_and_wakes_with_the_next_question(
    workspace: Database, tmp_path: Path
) -> None:
    notes: list[tuple[str, EndpointState]] = []
    world = World(
        workspace,
        tmp_path,
        idle=0.4,
        note=lambda action, endpoint: notes.append((action, endpoint.state)),
    )
    try:
        endpoint = world.ready(world.controller.start(ModelRef.base(BASE), CHAT))
        eventually(lambda: world.controller.get(endpoint.id).state is EndpointState.SLEEPING)
        eventually(lambda: world.servers() == [])
        assert world.controller.get(endpoint.id) in world.controller.endpoints()
        before = time.monotonic()
        answer = world.ask(endpoint)
        assert time.monotonic() - before < 0.3, "the first caller does not wait for minutes"
        assert (answer.status_code, answer.headers["retry-after"]) == (503, "20")
        error = answer.json()["error"]
        assert error["code"] == "serving.starting"
        assert "The model is starting, because nobody used it for a while" in error["message"]
        eventually(lambda: world.ask(endpoint).status_code == 200)
        assert world.said(endpoint) == "the base"
        assert world.controller.get(endpoint.id).base_url == endpoint.base_url
        assert notes[:2] == [
            ("serving.model_stopped", EndpointState.SLEEPING),
            ("serving.model_started", EndpointState.STARTING),
        ]
        # The app itself starts it as before, and gets the same address.
        eventually(lambda: world.controller.get(endpoint.id).state is EndpointState.SLEEPING)
        again = world.controller.start(ModelRef.base(BASE), CHAT)
        assert again.id == endpoint.id
        assert world.said(world.ready(again)) == "the base"
    finally:
        world.close()


def test_a_model_that_sleeps_and_finds_no_room(workspace: Database, tmp_path: Path) -> None:
    world = World(workspace, tmp_path, idle=0.3)
    try:
        world.set_memory(total=64 * 1024**3, free=48 * 1024**3)
        endpoint = world.ready(world.controller.start(ModelRef.base(BASE), CHAT))
        eventually(lambda: world.controller.get(endpoint.id).state is EndpointState.SLEEPING)
        eventually(lambda: not world.controller._groups)  # Its server has ended too.
        world.set_memory(total=64 * 1024**3, free=1024**2)

        def says_why() -> bool:
            answer = world.ask(endpoint)
            return answer.status_code == 503 and "1 MB is free" in answer.text

        eventually(says_why)
        assert world.controller.get(endpoint.id).state is EndpointState.SLEEPING
        world.set_memory(total=64 * 1024**3, free=48 * 1024**3)
        eventually(lambda: world.ask(endpoint).status_code == 200)
        eventually(lambda: world.controller.get(endpoint.id).state is EndpointState.SLEEPING)
        assert world.controller.stop(endpoint.id).state is EndpointState.STOPPED
        started = world.started()
        assert world.ask(endpoint).json()["error"]["code"] == "serving.stopped"
        assert world.controller.get(endpoint.id).state is EndpointState.STOPPED
        assert world.started() == started
    finally:
        world.close()


# --- the ledger ---


def test_the_time_of_every_gpu_is_in_the_ledger(world: Copied) -> None:
    world.rules.wishes = Wish(least=2, most=2)
    eventually(lambda: world.servers_now() == 2)
    begin = time.monotonic()
    world.flood(2, at_once=4, text="write 0 0.2").join()
    world.meter.used(world.live.id, 1234)
    time.sleep(1)
    world.controller.stop(world.live.id)
    took = time.monotonic() - begin
    assert len(world.ledger) == 2, "one for each GPU"
    assert len({time_.key for time_ in world.ledger}) == 2
    for held in world.ledger:
        assert (held.gpu, held.path) == ("sample-gpu", THIS_COMPUTER)
        assert held.seconds >= took - 1
        assert held.busy_seconds is not None
        assert 1 <= held.busy_seconds <= 3
        assert held.busy_seconds < held.seconds
        assert [line.line_id for line in held.lines] == [world.line_id]
    assert max(line.tokens for held in world.ledger for line in held.lines) == 1234


def test_a_model_for_a_test_costs_only_while_it_waits(workspace: Database, tmp_path: Path) -> None:
    """`llm` writes the time of its questions into the ledger itself."""
    ledger: list[GpuTime] = []
    meter = Meter(ledger.append, lambda gpu: "sample-gpu", utc_now)
    world = World(workspace, tmp_path, engine=Engine.VLLM, meter=meter, idle=1.2)
    try:
        version = world.adapter("I am a test")
        endpoint = world.ready(world.controller.start(ModelRef.version(version.id), CHAT))
        assert world.ask(endpoint, "write 0 2").status_code == 200
        eventually(lambda: world.controller.get(endpoint.id).state is EndpointState.SLEEPING)
        eventually(lambda: len(ledger) == 1)
        (held,) = ledger
        assert (held.busy_seconds, held.seconds) == (0, 1) or held.seconds == 2
        assert [line.line_id for line in held.lines] == [version.line_id]
        time.sleep(0.5)
        assert len(ledger) == 1, "a model that sleeps costs nothing"
    finally:
        world.close()


def test_a_ledger_that_takes_nothing_for_a_while() -> None:
    taken: list[GpuTime] = []
    is_broken = [True]

    def write(time_: GpuTime) -> None:
        if is_broken[0]:
            raise OSError("made up")
        taken.append(time_)

    now = [0.0]
    start = utc_now()
    meter = Meter(
        write,
        lambda gpu: "sample-gpu",
        lambda: start + timedelta(seconds=now[0]),
        seconds=lambda: now[0],
    )
    from nx_engine.fakes.compute import workstation
    from nx_engine.modules.serving.work import Work

    held = meter.begin(workstation().gpus[0], Work(lambda: now[0]), start, 0.0)
    now[0] = 900.0
    meter.count([held], {"line-1": ["one"]}, "one")
    assert taken == []
    is_broken[0] = False
    now[0] = 900.0 + 7300.0  # The computer slept.
    meter.count([held], {"line-1": ["one"]}, "one")
    assert [time_.seconds for time_ in taken] == [900, 3600, 3600, 100]
    assert [(time_.started_at - start).total_seconds() for time_ in taken] == [0, 900, 4500, 8100]
    assert len({time_.key for time_ in taken}) == 4
