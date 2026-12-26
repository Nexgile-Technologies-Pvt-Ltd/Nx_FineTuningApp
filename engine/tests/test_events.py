"""Live events: `core.events` and the stream to the screens."""

import json
import threading
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
import sqlalchemy as sa
import uvicorn
from nx_engine.core import db, events, jobs
from nx_engine.core.api import create_app
from nx_engine.core.disks import DiskFullError
from nx_engine.core.models import EventRow
from nx_engine.core.settings import Settings
from nx_engine.core.types import utc_now

pytestmark = pytest.mark.timeout(60)


def until(happened: Callable[[], object], seconds: float = 10) -> None:
    end = time.monotonic() + seconds
    while not happened():
        assert time.monotonic() < end, "this did not happen in time"
        time.sleep(0.01)


def test_events_arrive_in_order_and_by_topic(workspace: db.Database) -> None:
    all_of_them: list[events.Event] = []
    some: list[events.Event] = []
    events.subscribe([], all_of_them.extend)
    stop = events.subscribe("jobs", some.extend)
    for number in range(3):
        events.publish("jobs.changed", {"number": number})
        events.publish("jobsearch.found", {"number": number})
    until(lambda: len(all_of_them) == 6)
    assert [event.data["number"] for event in some] == [0, 1, 2]
    assert [event.id for event in all_of_them] == sorted({event.id for event in all_of_them})
    stop()
    events.publish("jobs.changed", {})
    until(lambda: len(all_of_them) == 7)
    assert len(some) == 3


def test_an_event_of_a_block_that_fails_is_never_sent(workspace: db.Database) -> None:
    got: list[events.Event] = []
    events.subscribe("test", got.extend)
    with pytest.raises(KeyError), db.session():
        events.publish("test.lost", {})
        raise KeyError
    with db.session():
        with pytest.raises(KeyError), db.session():
            events.publish("test.lost_inside", {})
            raise KeyError
        events.publish("test.kept", {})
        time.sleep(0.3)
        assert got == []  # not before the block is saved
    until(lambda: got)
    assert [event.topic for event in got] == ["test.kept"]


def test_one_listener_that_fails_does_not_stop_the_others(workspace: db.Database) -> None:
    got: list[events.Event] = []

    def broken(group: object) -> None:
        raise RuntimeError

    events.subscribe("test", broken)
    events.subscribe("test", got.extend)
    events.publish("test.one", {})
    until(lambda: got)
    events.publish("test.two", {})
    until(lambda: len(got) == 2)


def test_only_the_latest_progress_goes_out(workspace: db.Database) -> None:
    got: list[events.Event] = []
    events.subscribe("test", got.extend)
    for number in range(5000):
        events.publish("test.progress", {"number": number}, latest="job-1")
    until(lambda: got and got[-1].data["number"] == 4999)
    assert len(got) < 100
    with db.read_session() as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(EventRow)) == 0


def test_wrong_events_are_refused(workspace: db.Database) -> None:
    with pytest.raises(ValueError, match="is not a topic"):
        events.publish("changed", {})
    with pytest.raises(ValueError, match="larger than"):
        events.publish("test.large", {"text": "a" * events.LARGEST})
    with pytest.raises(TypeError):
        events.publish("test.odd", {"time": utc_now()})


def test_thousands_of_events_a_second_are_grouped(workspace: db.Database) -> None:
    groups: list[int] = []
    events.subscribe("test", lambda group: groups.append(len(group)))
    commits = 0

    def count(_session: object) -> None:
        nonlocal commits
        commits += 1

    sa.event.listen(workspace.engine, "commit", count)
    began = time.monotonic()
    for number in range(20_000):
        events.publish("test.flood", {"number": number})
    until(lambda: sum(groups) == 20_000)
    took = time.monotonic() - began
    assert took < 10
    assert len(groups) <= took / events.GROUP_FOR + 2
    assert commits <= len(groups) + 5


def test_old_events_go_away(workspace: db.Database) -> None:
    got: list[events.Event] = []
    events.subscribe("test", got.extend)
    events.publish("test.one", {})
    until(lambda: got)
    with db.session() as session:
        session.execute(sa.update(EventRow).values(at=utc_now() - 2 * events.KEEP_FOR))
    events.forget_old()
    with db.read_session() as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(EventRow)) == 0
    assert timedelta(hours=1) < events.KEEP_FOR


# --- What a screen that was away gets -----------------------------------------------------------------------


def send(count: int, begin: int = 0) -> None:
    got: list[events.Event] = []
    stop = events.subscribe("test", got.extend)
    for number in range(begin, begin + count):
        events.publish("test.number", {"number": number})
    until(lambda: len(got) == count)
    stop()


def numbers_since(last: int) -> list[int] | None:
    found = events.hub().since(last, ["test"])
    return None if found is None else [event.data["number"] for event in found]


def test_the_past_is_complete_from_memory_and_from_the_disk(workspace: db.Database) -> None:
    begin = events.hub().newest
    send(10)
    assert numbers_since(begin) == list(range(10))
    assert numbers_since(begin + 4) == list(range(4, 10))
    assert numbers_since(begin + 10) == []
    events.close_hub()
    events.open_hub()  # as after a restart of the engine
    assert numbers_since(begin + 4) == list(range(4, 10))
    send(2, begin=10)
    assert numbers_since(begin + 4) == list(range(4, 12))


def test_a_gap_is_never_silent(
    workspace: db.Database, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    begin = events.hub().newest
    send(10)
    assert numbers_since(events.hub().newest + 1000) is None  # from another workspace
    with db.session() as session:
        session.execute(sa.delete(EventRow).where(EventRow.id <= begin + 5))
    events.close_hub()
    events.open_hub()
    assert numbers_since(begin + 3) is None
    assert numbers_since(begin + 7) == [7, 8, 9]

    def full(self: db.Database) -> object:
        raise DiskFullError(tmp_path, 1)

    with monkeypatch.context() as patch:
        patch.setattr(db.Database, "session", full)
        send(1, begin=10)  # sent all the same
    assert numbers_since(begin + 7) is None


# --- The stream over HTTP ----------------------------------------------------------------------------------------


@pytest.fixture
def server(settings: Settings) -> Iterator[str]:
    """A real server, because the test client cannot hang up in the middle of an answer."""
    config = uvicorn.Config(create_app(settings), port=0, log_config=None, access_log=False)
    running = uvicorn.Server(config)
    thread = threading.Thread(target=running.run, daemon=True)
    thread.start()
    until(lambda: running.started)
    yield f"http://127.0.0.1:{running.servers[0].sockets[0].getsockname()[1]}/api/v1/core/events"
    events.stop_listening()
    running.should_exit = True
    thread.join(10)
    assert not thread.is_alive()


def read(
    address: str, count: int, last: str | None = None, topics: str = "test"
) -> list[tuple[str, str, object]]:
    """Read this many events, then hang up."""
    headers = {"Authorization": "Bearer test-token"}
    if last is not None:
        headers["Last-Event-ID"] = last
    found = []
    with httpx.stream(
        "GET", address, params={"topics": topics}, headers=headers, timeout=20
    ) as answer:
        assert answer.status_code == 200
        assert answer.headers["content-type"].startswith("text/event-stream")
        event_id = topic = ""
        for line in answer.iter_lines():
            name, _, value = line.partition(": ")
            if name == "id":
                event_id = value
            elif name == "event":
                topic = value
            elif name == "data":
                found.append((event_id, topic, json.loads(value)))
                if len(found) == count:
                    return found
    return found


def test_a_screen_that_reconnects_misses_and_repeats_nothing(server: str) -> None:
    ((last, topic, _),) = read(server, 1)
    assert topic == events_connected()
    writer_done = threading.Event()

    def write() -> None:
        for number in range(3000):
            events.publish("test.number", {"number": number})
            time.sleep(0.0005)
        writer_done.set()

    threading.Thread(target=write, daemon=True).start()
    got: list[object] = []
    while len(got) < 3000:
        part = read(server, min(137, 3000 - len(got)), last)
        last = part[-1][0]
        got += [data["number"] for _, _, data in part]  # type: ignore[index]
    assert got == list(range(3000))
    assert writer_done.wait(10)


def events_connected() -> str:
    from nx_engine.core.event_stream import CONNECTED

    return CONNECTED


def test_a_screen_that_was_away_for_too_long_is_told(server: str) -> None:
    assert [topic for _, topic, _ in read(server, 1, last="7")] == [events.MISSED]


def test_closing_the_workspace_ends_the_streams(server: str) -> None:
    def close_when_the_screen_listens() -> None:
        until(lambda: any(one.on_close for one in [*events.hub()._listeners.values()]))
        events.close_hub()

    threading.Thread(target=close_when_the_screen_listens, daemon=True).start()
    assert [topic for _, topic, _ in read(server, 5)] == [events_connected()]
    events.open_hub()


def test_a_screen_that_connects_while_the_workspace_closes_does_not_wait_for_ever(
    workspace: db.Database,
) -> None:
    hub = events.hub()  # the question has arrived, and then the workspace closes
    events.close_hub()
    told: list[str] = []
    hub.listen(["test"], lambda _group: None, lambda: told.append("no more will come"))
    assert told == ["no more will come"]
    events.open_hub()


def test_job_events_reach_the_screen(server: str) -> None:
    with pytest.raises(LookupError):
        jobs.submit("test.unknown")
    ((last, _, _),) = read(server, 1, topics="jobs")
    events.publish("jobs.changed", {"id": "1", "state": "running"})
    assert read(server, 1, last, topics="jobs")[0][1:] == (
        "jobs.changed",
        {"id": "1", "state": "running"},
    )
