"""The time of GPUs that are paid by the hour, in the ledger and against a budget (DST-8).
ALL PRICES AND TIMES HERE ARE MADE UP."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts import serving
from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.compute import ComputeError, Gpu, GpuVendor
from nx_engine.contracts.cost import (
    THIS_COMPUTER,
    Activity,
    Budget,
    BudgetScope,
    CostEntry,
    CostFilter,
    CostScope,
    CostSource,
    GroupBy,
    SourceKind,
)
from nx_engine.contracts.llm import BudgetRefusedError, CallContext
from nx_engine.contracts.pricing import GpuUsage, Money, TokenUsage
from nx_engine.contracts.serving import ModelRef
from nx_engine.core.types import utc_now
from nx_engine.modules.llm.connections import ConnectionNotValidError
from nx_engine.modules.llm.gpu_time import GpuClock, Gpus, GpuWork, ThisGpu

from .stand_in import StandIn, openai_says
from .support import OPEN, SMALL, World, ask

AT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
RENTED = "own_gpu:sample-cloud"
JOB = CallContext(project_id="p1", job_id="j1")


class Time:
    """A clock that moves only when the test says so."""

    def __init__(self) -> None:
        self.seconds = 0.0

    def __call__(self) -> float:
        return self.seconds


def work(job: str = "j1", gpus: Gpus | None = None, *, request: bool = False) -> GpuWork:
    kind = SourceKind.REQUEST if request else SourceKind.JOB
    return GpuWork(
        gpus or Gpus(RENTED, "sample-gpu"),
        CostScope(activity=Activity.GENERATION, job_id=None if request else job),
        CostSource(kind, job),
    )


@pytest.fixture
def time() -> Time:
    return Time()


@pytest.fixture
def written() -> list[CostEntry]:
    return []


@pytest.fixture
def clock(time: Time, written: list[CostEntry]) -> GpuClock:
    return GpuClock(written.append, lambda: AT, time)


def seconds(entries: Sequence[CostEntry], job: str | None = None) -> int:
    found = 0
    for entry in entries:
        assert isinstance(entry.usage, GpuUsage)
        found += entry.usage.seconds if job in (None, entry.source.id) else 0
    return found


# --- the clock --------------------------------------------------------------------------


def test_one_call(clock: GpuClock, time: Time, written: list[CostEntry]) -> None:
    with clock.working(work(gpus=Gpus(RENTED, "sample-gpu", 2))):
        time.seconds = 12.0
    (entry,) = written
    assert entry.usage == GpuUsage(2, 12)
    assert (entry.item, entry.path, entry.occurred_at) == ("sample-gpu", RENTED, AT)
    assert entry.source == CostSource(SourceKind.JOB, "j1")


def test_calls_at_the_same_time_count_once(
    clock: GpuClock, time: Time, written: list[CostEntry]
) -> None:
    """Four calls of ten seconds next to each other are ten seconds, and not forty."""
    calls = [clock.working(work()) for _ in range(4)]
    for call in calls:
        call.__enter__()
    time.seconds = 10.0
    for call in calls:
        call.__exit__(None, None, None)
    assert seconds(written) == 10


def test_two_jobs_share_the_time_in_which_both_ask(
    clock: GpuClock, time: Time, written: list[CostEntry]
) -> None:
    """A asks from 0 to 20 and B from 10 to 40: A pays 10 + 5, and B 5 + 20."""
    a, b = clock.working(work("a")), clock.working(work("b"))
    a.__enter__()
    time.seconds = 10.0
    b.__enter__()
    time.seconds = 20.0
    a.__exit__(None, None, None)
    time.seconds = 40.0
    b.__exit__(None, None, None)
    assert (seconds(written, "a"), seconds(written, "b")) == (15, 25)


def test_two_gpus_do_not_share(clock: GpuClock, time: Time, written: list[CostEntry]) -> None:
    with clock.working(work("a")), clock.working(work("b", Gpus(THIS_COMPUTER, "here"))):
        time.seconds = 10.0
    assert (seconds(written, "a"), seconds(written, "b")) == (10, 10)


def test_short_calls_of_a_job_add_up(clock: GpuClock, time: Time, written: list[CostEntry]) -> None:
    """Rounding each of them would make a thousand seconds or none out of 400."""
    for _ in range(1000):
        with clock.working(work()):
            time.seconds += 0.4
        time.seconds += 5.0  # nobody asks, so it does not count
    assert 399 <= seconds(written) <= 400
    assert all(isinstance(entry.usage, GpuUsage) for entry in written)


def test_a_call_without_a_job_is_never_lost(
    clock: GpuClock, time: Time, written: list[CostEntry]
) -> None:
    with clock.working(work("call-1", request=True)):
        time.seconds = 0.2
    assert seconds(written) == 1


def test_a_long_job_is_written_every_minute(
    clock: GpuClock, time: Time, written: list[CostEntry]
) -> None:
    """So a budget by the hour stops it in time, although some call is always open."""
    outer = clock.working(work())
    outer.__enter__()
    for _ in range(30):
        with clock.working(work()):
            time.seconds += 10.0
    assert [entry.usage for entry in written] == [GpuUsage(1, 60)] * 5
    outer.__exit__(None, None, None)
    assert len({entry.key for entry in written}) == 5


def test_the_time_of_a_call_that_failed_counts(
    clock: GpuClock, time: Time, written: list[CostEntry]
) -> None:
    with pytest.raises(OSError, match="gone"), clock.working(work()):
        time.seconds = 7.0
        raise OSError("gone")
    assert seconds(written) == 7


def test_many_jobs_leave_nothing_behind(clock: GpuClock, time: Time) -> None:
    for job in range(1000):
        with clock.working(work(f"job-{job}")):
            time.seconds += 0.5
    (state,) = clock._states.values()
    assert not state.open
    assert len(state.owed) <= 200


def test_no_second_is_lost_between_threads(written: list[CostEntry]) -> None:
    clock = GpuClock(written.append)

    def call(number: int) -> None:
        with clock.working(work(f"job-{number % 3}")):
            pass

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(call, range(500)))
    (state,) = clock._states.values()
    assert not state.open


# --- the GPU of this computer ---------------------------------------------------------------


def of_this_computer(gpu: Gpu | None, prices: Sequence[str] = ()) -> ThisGpu:
    compute: Any = SimpleNamespace(probe=lambda: SimpleNamespace(chosen_gpu=gpu))
    pricing: Any = SimpleNamespace(
        gpu_price=lambda name, path, at: SimpleNamespace(price=1 if name in prices else None)
    )
    return ThisGpu(lambda: compute, pricing)


def test_the_gpu_of_this_computer_has_the_name_of_the_price_book() -> None:
    gpu = Gpu(id="0", vendor=GpuVendor.NVIDIA, name="Sample GPU 24 GB", can_serve=True)
    assert of_this_computer(gpu).name() == "sample-gpu-24-gb"
    assert of_this_computer(gpu, [gpu.name]).name() == "Sample GPU 24 GB"
    assert of_this_computer(None).name() is None
    weak = Gpu(id="0", vendor=GpuVendor.NVIDIA, name="Sample", can_serve=False)
    assert of_this_computer(weak).name() is None


def test_a_check_that_fails_does_not_stop_a_call() -> None:
    def broken() -> Any:
        raise ComputeError("Sample: the check failed.")

    assert ThisGpu(broken, SimpleNamespace()).name() is None  # type: ignore[arg-type]


# --- the client ---------------------------------------------------------------------------


def hourly(client: TestClient, path: str, dollars: str, gpu: str = "sample-gpu") -> None:
    """A made-up price in the real price book."""
    price = {
        "item": gpu,
        "path": path,
        "currency": "USD",
        "starts_on": "2026-01-01",
        "read_on": utc_now().date().isoformat(),
        "source_url": "https://example.com/made-up-prices",
        "source_note": "Made-up sample price",
        "hourly": dollars,
    }
    answer = client.post("/api/v1/pricing/prices", json=price)
    assert answer.status_code == 201, answer.text


@pytest.fixture
def server() -> Iterator[StandIn]:
    with StandIn(openai_says("Hello there")) as server:
        yield server


def gpu_entries(world: World) -> list[CostEntry]:
    return [entry for entry in world.ledger if isinstance(entry.usage, GpuUsage)]


def test_a_rented_server_costs_hours_beside_its_tokens(
    client: TestClient, world: World, server: StandIn
) -> None:
    """Its price is one dollar for a second."""
    hourly(client, RENTED, "3600")
    world.connect(server, OPEN, path=RENTED, gpu="sample-gpu", gpu_count=2)
    world.llm.generate(ask(context=CallContext(project_id="p1")), Purpose.TEACHER)
    (entry,) = gpu_entries(world)
    assert entry.usage == GpuUsage(2, 1)
    assert (entry.item, entry.path) == ("sample-gpu", RENTED)
    assert entry.scope.activity is Activity.GENERATION
    (tokens,) = (one for one in world.ledger if isinstance(one.usage, TokenUsage))
    assert tokens.item == OPEN
    total = world.cost.totals(GroupBy.NOTHING, CostFilter(project_id="p1")).total
    assert [amount.show() for amount in total.amounts] == [Money.from_decimal("2", "USD").show()]
    assert total.open_entries == 0


def test_a_budget_stops_a_server_that_is_paid_by_the_hour(
    client: TestClient, world: World, server: StandIn
) -> None:
    """A minute costs 0.133, so one of 8 calls at the same time holds 0.017."""
    hourly(client, RENTED, "8")
    world.connect(server, OPEN, path=RENTED, gpu="sample-gpu")
    limit = Money.from_decimal("0.01", "USD")
    budget = Budget(name="Sample", scope=BudgetScope.PROJECT, scope_id="p1", limit=limit)
    world.cost.set_budget(budget, reason="Sample")
    with pytest.raises(BudgetRefusedError):
        world.llm.generate(ask(context=JOB), Purpose.TEACHER)
    assert server.requests == []


def test_a_rented_gpu_without_a_price_is_not_free(world: World, server: StandIn) -> None:
    world.connect(server, OPEN, path=RENTED, gpu="sample-gpu")
    world.llm.generate(ask(context=CallContext(project_id="p2")), Purpose.TEACHER)
    total = world.cost.totals(GroupBy.NOTHING, CostFilter(project_id="p2")).total
    assert total.open_entries == 1
    limit = Money.from_decimal("100", "USD")
    budget = Budget(name="Sample", scope=BudgetScope.PROJECT, scope_id="p1", limit=limit)
    world.cost.set_budget(budget, reason="Sample")
    with pytest.raises(BudgetRefusedError):
        world.llm.generate(ask(context=JOB, text="Another question"), Purpose.TEACHER)


def test_the_gpu_of_this_computer_counts_and_is_free(world: World, server: StandIn) -> None:
    world.gpu = "sample-gpu"
    world.connect(server, OPEN, path=THIS_COMPUTER)
    result = world.llm.generate(ask(context=CallContext(project_id="p1")), Purpose.TEACHER)
    assert result.cost_micros == 0
    (entry,) = gpu_entries(world)
    assert (entry.path, entry.item) == (THIS_COMPUTER, "sample-gpu")
    assert world.cost.totals(GroupBy.NOTHING).total.open_entries == 0


def test_a_server_for_real_users_writes_its_own_time(world: World, server: StandIn) -> None:
    """`serving` splits it between the model lines, so a second entry would count it twice."""
    world.gpu = "sample-gpu"
    world.serving.server = server
    running = world.serving.start(ModelRef.base(SMALL), serving.Purpose.EVALUATION)
    world.serving.live = {running.id}
    world.llm.generate(ask(SMALL, endpoint_id=running.id), Purpose.TEACHER)
    assert gpu_entries(world) == []
    world.serving.live.clear()
    world.llm.generate(ask(SMALL, "Another", endpoint_id=running.id), Purpose.TEACHER)
    assert len(gpu_entries(world)) == 1


def test_a_processor_has_no_gpu_time(world: World, server: StandIn) -> None:
    world.connect(server, OPEN, path=THIS_COMPUTER)
    world.llm.generate(ask(), Purpose.TEACHER)
    assert gpu_entries(world) == []


def test_the_route_names_the_gpu(world: World, server: StandIn) -> None:
    world.connect(server, OPEN, path=RENTED, gpu="sample-gpu", gpu_count=4)
    route = world.llm.find_route(OPEN)
    assert (route.price_path, route.gpu, route.gpu_count) == (RENTED, "sample-gpu", 4)


@pytest.mark.parametrize(
    ("changes", "says"),
    [
        ({"path": RENTED}, "the name of its GPU is missing"),
        ({"path": RENTED, "gpu": "x" * 101}, "longer than 100 characters"),
        ({"path": RENTED, "gpu": "sample-gpu", "gpu_count": 0}, "between 1 and 64"),
        ({"path": "direct:sample", "gpu": "sample-gpu"}, "has a price for each token, and no GPU"),
    ],
)
def test_a_connection_says_which_gpu(
    world: World, server: StandIn, changes: dict[str, Any], says: str
) -> None:
    with pytest.raises(ConnectionNotValidError, match=says) as error:
        world.connect(server, OPEN, **changes)
    assert error.value.next_step
