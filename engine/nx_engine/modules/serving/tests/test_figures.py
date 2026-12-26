"""SRV-5: speed, errors and use of each live version. #140."""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from nx_engine.contracts.router import Router
from nx_engine.contracts.serving import (
    Endpoint,
    EndpointState,
    Engine,
    ModelRef,
    Purpose,
    RequestOutcome,
    RequestRecord,
    Serving,
)
from nx_engine.core import registry
from nx_engine.core.db import Database
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.fakes.compute import FakeCompute
from nx_engine.fakes.registry import SAMPLE_LINE_ID as LINE
from nx_engine.fakes.router import FakeRouter
from nx_engine.modules.serving.figures import KEPT, Figures
from nx_engine.modules.serving.models import GpuUseRow, RequestRow, ServedRow
from sqlalchemy import func, select

from .support import GB, eventually, legal_hold
from .test_chats import Desk
from .test_chats import desk as desk  # A fixture.
from .test_line_routes import ended
from .test_lines import Town

FROM = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
OK, ERROR, CANCELLED = RequestOutcome.OK, RequestOutcome.ERROR, RequestOutcome.CANCELLED


@dataclass
class Book:
    """The figures of one workspace, with a clock and GPUs that a test sets."""

    database: Database
    now: datetime = FROM
    gpus: dict[str, float | None] = field(default_factory=dict)
    busy: list[tuple[str, str | None]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.figures = self.open()

    def open(self) -> Figures:
        return Figures(
            self.database.session,
            self.database.read_session,
            busy=lambda: self.busy,
            gpu_use=lambda gpu_id: self.gpus[gpu_id],
            clock=lambda: self.now,
        )

    def server(self, version: str = "v1", line: str = LINE) -> str:
        endpoint = Endpoint(
            id=new_id(),
            model=ModelRef.version(version),
            purpose=Purpose.PRODUCTION,
            engine=Engine.LLAMA_CPP,
            state=EndpointState.STARTING,
            base_url="",
            model_name=version,
            api_key="",
            created_at=self.now,
            line_id=line,
        )
        self.figures.served(endpoint)
        return endpoint.id

    def request(
        self,
        server: str,
        total_ms: float = 100.0,
        at: datetime = FROM,
        outcome: RequestOutcome = OK,
        **more: Any,
    ) -> None:
        self.figures.record(one_request(server, total_ms, at, outcome, **more))


def one_request(
    server: str, total_ms: float, at: datetime, outcome: RequestOutcome = OK, **more: Any
) -> RequestRecord:
    values: dict[str, Any] = {"agent": "agent-1", "first_token_ms": None} | more
    return RequestRecord(endpoint_id=server, at=at, total_ms=total_ms, outcome=outcome, **values)


@pytest.fixture
def book(workspace: Database) -> Book:
    return Book(workspace)


def nearest_rank(values: Sequence[float], percent: int) -> float:
    """The same definition from somebody else."""
    return float(np.percentile(values, percent, method="inverted_cdf"))


def test_known_values(book: Book) -> None:
    server = book.server()
    order = list(range(1, 201))
    random.Random(1).shuffle(order)
    for n in order:
        at = FROM + timedelta(seconds=n)
        book.request(server, n * 10.0, at, first_token_ms=float(n), output_tokens=30)
    stats = book.figures.stats("v1", FROM, FROM + HOUR)
    assert stats.first_token and stats.total
    assert (stats.total.p50_ms, stats.total.p95_ms, stats.total.requests) == (1000, 1900, 200)
    assert (stats.first_token.p50_ms, stats.first_token.p95_ms) == (100, 190)
    assert (stats.requests, stats.errors, stats.cancelled) == (200, 0, 0)
    assert stats.requests_per_minute == pytest.approx(200 / 60)
    assert stats.output_tokens_per_second == pytest.approx(200 * 30 / 3600)
    assert (stats.since, stats.until) == (FROM, FROM + HOUR)


def test_p95_is_not_an_average_of_averages(book: Book) -> None:
    server, dice = book.server(), random.Random(2)
    busy = [dice.uniform(100, 200) for _ in range(1000)]
    quiet = [dice.uniform(5000, 9000) for _ in range(10)]
    for hour, values in enumerate((busy, quiet)):
        for value in values:
            book.request(
                server, value, FROM + hour * HOUR + timedelta(seconds=dice.random() * 3599)
            )
    whole = book.figures.stats("v1", FROM, FROM + 2 * HOUR).total
    hours = [book.figures.stats("v1", FROM + n * HOUR, FROM + (n + 1) * HOUR).total for n in (0, 1)]
    assert whole and hours[0] and hours[1]
    assert whole.p95_ms == nearest_rank([*busy, *quiet], 95)
    assert whole.p50_ms == nearest_rank([*busy, *quiet], 50)
    average = (hours[0].p95_ms + hours[1].p95_ms) / 2
    assert whole.p95_ms < 250 < 4000 < average  # The average would be wrong by far.


def test_periods_side_by_side_count_each_request_once(book: Book) -> None:
    server = book.server()
    for minutes in (0, 59, 60, 61, 119, 120):
        book.request(server, at=FROM + timedelta(minutes=minutes))
    parts = [
        book.figures.stats("v1", FROM + n * HOUR, FROM + (n + 1) * HOUR).requests for n in range(3)
    ]
    assert parts == [2, 3, 1]


def test_no_traffic_is_not_zero_milliseconds(book: Book) -> None:
    book.server()
    stats = book.figures.stats("v1", FROM, FROM + HOUR)
    assert (stats.requests, stats.requests_per_minute) == (0, 0)
    assert (stats.first_token, stats.total, stats.output_tokens_per_second) == (None, None, None)
    assert stats.gpu_use_percent is None
    assert list(stats.agents) == []


def test_errors_and_cancelled_requests_are_apart(book: Book) -> None:
    server = book.server()
    refused = (RequestOutcome.REFUSED, "a")
    others = ((ERROR, "a"), (CANCELLED, "a"), (OK, None))
    for outcome, agent in ((OK, "a"), (OK, "b"), refused, *others):
        ms = 200.0 if outcome is OK else 99_999.0
        book.request(server, ms, outcome=outcome, agent=agent)
    stats = book.figures.stats("v1", FROM, FROM + HOUR)
    assert (stats.requests, stats.errors, stats.cancelled, stats.refused) == (6, 1, 1, 1)
    # A request that broke off says nothing about how long an answer takes.
    assert stats.total and (stats.total.p95_ms, stats.total.requests) == (200, 3)
    found = [(use.agent, use.requests, use.errors, use.cancelled) for use in stats.agents]
    assert found == [("a", 4, 1, 1), (None, 1, 0, 0), ("b", 1, 0, 0)]


def test_one_slow_request_in_a_small_sample(book: Book) -> None:
    server = book.server()
    for ms in (100, 110, 9000):
        book.request(server, ms)
    stats = book.figures.stats("v1", FROM, FROM + HOUR)
    # It decides p95, so the number of requests always comes with it.
    assert stats.total and (stats.total.p50_ms, stats.total.p95_ms) == (110, 9000)
    assert stats.total.requests == 3


def test_a_restart_changes_no_figure(book: Book) -> None:
    before = book.server()
    book.request(before, 100)
    book.figures.close()
    first = book.figures.stats("v1", FROM, FROM + HOUR)
    # The app starts again. The server has a new ID and has counted nothing yet.
    book.figures = book.open()
    after = book.server()
    book.request(after, 300)
    book.request(before, 200)  # The gateway reports it late.
    second = book.figures.stats("v1", FROM, FROM + HOUR)
    assert (first.requests, second.requests) == (1, 3)
    assert second.total and second.total.p50_ms == 200


def test_a_server_that_nobody_knows(book: Book, caplog: pytest.LogCaptureFixture) -> None:
    book.request("never seen")
    book.request(book.server())
    assert book.figures.stats("v1", FROM, FROM + HOUR).requests == 1
    assert "1 unknown model servers" in caplog.text


def test_a_database_that_is_full_for_a_moment(book: Book, monkeypatch: pytest.MonkeyPatch) -> None:
    server = book.server()
    book.request(server)
    with monkeypatch.context() as patch:
        patch.setattr(book.figures, "_session", lambda: (_ for _ in ()).throw(OSError("full")))
        with pytest.raises(OSError, match="full"):
            book.figures.write()
    book.request(server)
    assert book.figures.stats("v1", FROM, FROM + HOUR).requests == 2


def test_one_wrong_record_does_not_stop_the_others(
    book: Book, caplog: pytest.LogCaptureFixture
) -> None:
    server = book.server()
    book.request(server)
    book.request(server, None)  # type: ignore[arg-type]
    book.request(server)
    assert book.figures.stats("v1", FROM, FROM + HOUR).requests == 2
    assert "1 requests with a wrong record" in caplog.text
    book.request(server)
    assert book.figures.stats("v1", FROM, FROM + HOUR).requests == 3


def test_gpu_use(book: Book) -> None:
    book.busy = [("v1", "GPU-a"), ("v2", "GPU-a"), ("v3", "GPU-b"), ("v4", None)]
    book.gpus = {"GPU-a": 100.0, "GPU-b": None}
    book.figures.look_at_gpus()
    book.figures.look_at_gpus()
    book.now += timedelta(minutes=1)
    book.gpus["GPU-a"] = 10.0
    book.figures.look_at_gpus()

    def use(version: str, since: datetime = FROM) -> float | None:
        return book.figures.stats(version, since, FROM + HOUR).gpu_use_percent

    # From all three looks. The average of the two minutes would be 55.
    assert (use("v1"), use("v2")) == (70, 70)
    assert use("v1", FROM + timedelta(minutes=1)) == 10
    assert (use("v3"), use("v4")) == (None, None)  # The driver says nothing. No GPU.


def test_old_figures_go(book: Book, workspace: Database) -> None:
    old, running = book.server("old"), book.server("running")
    book.busy = [("running", "GPU-a")]
    book.gpus = {"GPU-a": 50.0}
    book.figures.look_at_gpus()
    book.request(old)
    book.request(running)
    book.now = FROM + KEPT + timedelta(minutes=5)
    new = book.server("new")
    book.request(new, at=book.now)
    book.request(running, at=book.now)
    book.figures.write()
    book.figures.forget_before(book.now - KEPT)
    with workspace.read_session() as session:
        assert session.scalar(select(func.count()).select_from(RequestRow)) == 2
        assert session.scalar(select(func.count()).select_from(GpuUseRow)) == 0
        assert set(session.scalars(select(ServedRow.version_id))) == {"running", "new"}


def test_a_legal_hold_keeps_its_figures_and_all_others_go(book: Book, workspace: Database) -> None:
    """ADM-10: `security` refuses each deletion that touches a row under a hold."""
    book.busy = [("held", "GPU-a"), ("old", "GPU-a")]
    book.gpus = {"GPU-a": 50.0}
    book.figures.look_at_gpus()
    for version in ("held", "old"):
        book.request(book.server(version))
    book.busy = []
    book.figures.write()
    with legal_hold("held"):
        book.figures.forget_before(FROM + HOUR)
    for table in (RequestRow, GpuUseRow, ServedRow):
        with workspace.read_session() as session:
            assert set(session.scalars(select(table.version_id))) == {"held"}


def test_the_threads_write_by_themselves(workspace: Database) -> None:
    looks: list[str] = []
    figures = Figures(
        workspace.session,
        workspace.read_session,
        busy=lambda: [("v1", "GPU-a")],
        gpu_use=lambda gpu_id: looks.append(gpu_id) or 40.0,  # type: ignore[func-returns-value]
        clock=utc_now,
        write_every=0.02,
        look_every=0.02,
    )
    figures.open()

    def rows() -> int:
        with workspace.read_session() as session:
            return session.scalar(select(func.count()).select_from(RequestRow)) or 0

    book = Book(workspace)
    server = book.server()
    book.figures = figures
    book.request(server, at=utc_now())
    eventually(lambda: rows() == 1 and len(looks) > 2)
    book.request(server, at=utc_now())
    figures.close()  # What is still waiting is written at the end.
    assert rows() == 2


# --- with real connections ---------------------------------------------------


@dataclass(frozen=True, slots=True)
class Kind:
    """What the stand-in server does with a request, in seconds."""

    first: float
    rest: float

    @property
    def total(self) -> float:
        return self.first + self.rest


QUICK, SLOW = Kind(0.10, 0.15), Kind(0.50, 0.60)
SPARE = 0.3
"""What this computer may add to a delay while other tests run. The Mac of GitHub added 0.19. It
stays below the distance between the two kinds, so that nobody can mix them up."""


def test_a_load_test_with_known_delays(workspace: Database, tmp_path: Path) -> None:
    """The way of a request from the gateway to a model server with set delays. The gateway
    itself is not here: `ask` measures and reports as it does."""
    town = Town(workspace, tmp_path)
    try:
        version = town.released("one two three")
        town.live(version)
        route = town.serving.route(LINE)
        assert route is not None
        slots = threading.Semaphore(2)  # So that no request waits for its turn.
        measured: list[float] = []

        def ask(number: int) -> None:
            kind = SLOW if number % 10 == 0 else QUICK
            with slots, httpx.Client(trust_env=False, timeout=20) as http:
                at, began, first, words = utc_now(), time.monotonic(), None, 0
                content = f"delay {kind.first} {kind.rest}"
                with http.stream(
                    "POST",
                    f"{route.endpoint.base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {route.endpoint.api_key}"},
                    json={"stream": True, "messages": [{"role": "user", "content": content}]},
                ) as reply:
                    for line in reply.iter_lines():
                        if '"content"' in line:
                            first = first or (time.monotonic() - began) * 1000
                            words += 1
                total = (time.monotonic() - began) * 1000
            measured.append(total)
            town.serving.record_request(
                RequestRecord(
                    endpoint_id=route.endpoint.id,
                    at=at,
                    agent=f"agent-{number % 2}",
                    first_token_ms=first,
                    total_ms=total,
                    output_tokens=words,
                    outcome=OK,
                )
            )

        began = utc_now()
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(ask, range(40)))
        until = utc_now()
        stats = town.serving.stats(version.id, began, until)
        assert stats.first_token and stats.total
        assert stats.requests == stats.total.requests == stats.first_token.requests == 40
        for found, percent, kind in (
            (stats.first_token.p50_ms, 50, QUICK.first),
            (stats.first_token.p95_ms, 95, SLOW.first),
            (stats.total.p50_ms, 50, QUICK.total),
            (stats.total.p95_ms, 95, SLOW.total),
        ):
            assert kind <= found / 1000 < kind + SPARE, percent
        assert stats.total.p95_ms == nearest_rank(measured, 95)
        seconds = (until - began).total_seconds()
        assert stats.output_tokens_per_second == pytest.approx(40 * 3 / seconds)
        assert stats.requests_per_minute == pytest.approx(40 * 60 / seconds)
        assert [(use.agent, use.requests) for use in stats.agents] == [
            ("agent-0", 20),
            ("agent-1", 20),
        ]
    finally:
        town.serving.close()
        town.close()


def test_the_gpu_of_a_live_version_is_looked_at(workspace: Database, tmp_path: Path) -> None:
    compute = FakeCompute()
    town = Town(workspace, tmp_path, compute=compute)
    try:
        town.set_memory(total=24 * GB, free=24 * GB, on_gpu=True)
        compute.busy = 80.0
        tried = town.adapter("only a test")
        town.ready(town.serving.start(ModelRef.version(tried.id), Purpose.EVALUATION))
        version = town.released("live")
        town.live(version)
        gpu = compute.machine.gpus[0].id
        assert town.controller.gpus_at_work() == [(version.id, gpu)]
        town.serving.figures.look_at_gpus()
        now = utc_now()
        stats = town.serving.stats(version.id, now - HOUR, now + HOUR)
        assert stats.gpu_use_percent == 80
    finally:
        town.serving.close()
        town.close()


def test_the_route(desk: Desk) -> None:
    router = FakeRouter()
    registry.current().provide(Router, router)
    agent = next(iter(router.agents.values()))
    first, second = desk.version("I am v1"), desk.version("I am v2")
    line = first.line_id
    servers = []
    for version in (first, second):
        desk.versions.allow(version.id)
        asked = desk.call("POST", f"/lines/{line}/switch", 202, json={"version_id": version.id})
        assert ended(desk, asked)["state"] == "done"
        servers.append(desk.call("GET", f"/lines/{line}")["live"]["server_id"])

    empty = desk.call("GET", f"/lines/{line}/figures")
    [only] = empty["versions"]
    assert (only["name"], only["is_live"], only["requests"]) == ("v2", True, 0)
    assert (only["total"], only["first_token"], only["gpu_use_percent"]) == (None, None, None)
    assert only["agents"] == []

    now, serving = utc_now(), registry.get(Serving)
    for record in (
        one_request(servers[0], 120, now, agent=agent.id, first_token_ms=30.0, output_tokens=5),
        one_request(servers[0], 1, now, ERROR, agent="gone"),
    ):
        serving.record_request(record)
    until = (now + timedelta(minutes=1)).isoformat()
    shown = desk.call("GET", f"/lines/{line}/figures", params={"until": until})
    live, before = shown["versions"]
    assert (live["name"], live["requests"], before["name"], before["is_live"]) == (
        "v2",
        0,
        "v1",
        False,
    )
    assert before["total"] == {"p50_ms": 120, "p95_ms": 120, "requests": 1}
    assert before["first_token"]["p95_ms"] == 30
    assert {use["name"]: use["errors"] for use in before["agents"]} == {
        agent.name: 0,
        "A deleted agent": 1,
    }
    assert shown["kept_days"] == 90
    refused = desk.call("GET", f"/lines/{line}/figures", 400, params={"since": until})
    assert refused["code"] == "serving.period"
    desk.call("GET", f"/lines/{new_id()}/figures", 404)
