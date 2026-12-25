"""Jobs for the tests. The job process imports this file by its name."""

from __future__ import annotations

import contextlib
import io
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextvars import ContextVar
from datetime import timedelta
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from nx_engine.contracts.hello import Hello
from nx_engine.core import artifacts, bridge, db, events, jobs, registry
from nx_engine.core.errors import RefusedError

ended: list[jobs.Job] = []
"""What `on_end` got, in the engine."""


def note(text: str) -> None:
    """Runs in the engine: append a line to a table of the test."""
    with db.session() as session:
        session.execute(sa.text("CREATE TABLE IF NOT EXISTS test_notes (text TEXT)"))
        session.execute(sa.text("INSERT INTO test_notes VALUES (:text)"), {"text": text})


def numbers(count: int) -> Iterator[int]:
    """Runs in the engine: yields more than fits in one message."""
    yield from range(count)


def refuse() -> None:
    """Runs in the engine."""
    raise RefusedError("The rule says no.", next_step="Ask for something else.", code="test.no")


caller: ContextVar[str | None] = ContextVar("caller", default=None)
"""Who acts now, in the engine. The test plays `security`."""


@contextlib.contextmanager
def acting(name: str | None) -> Iterator[None]:
    before = caller.set(name)
    try:
        yield
    finally:
        caller.reset(before)


def who_acts() -> str | None:
    """Runs in the engine."""
    return caller.get()


def names() -> Iterator[str | None]:
    """Runs in the engine: who acts at the start, and after the first part has gone out."""
    yield from (caller.get() for _ in range(3_000))


def slow_call(seconds: float) -> bool:
    """Runs in the engine for long, unless the job is cancelled."""
    until = time.monotonic() + seconds
    while time.monotonic() < until and not jobs.asked_to_stop():
        time.sleep(0.02)
    note("the slow call ended")
    return jobs.asked_to_stop()


@jobs.handler("test.count", title="Count", resumable=True, on_end=ended.append)
def count(job: jobs.Running, payload: dict[str, Any]) -> dict[str, Any]:
    """Save a point after each step, and note it in the database."""
    begin = job.checkpoint or 0
    for number in range(begin + 1, payload["to"] + 1):
        job.in_engine(note, f"{job.id} {number}")
        job.progress(number, payload["to"], f"Step {number}")
        job.save(number)
        time.sleep(payload.get("pause", 0))
    return {"counted": payload["to"], "began_at": begin, "attempt": job.attempt}


@jobs.handler("test.wait", title="Wait", parallel=8, on_end=ended.append)
def wait(job: jobs.Running, payload: dict[str, Any]) -> None:
    """Work for a while without a way to go on after a restart."""
    until = time.monotonic() + payload.get("seconds", 60)
    while time.monotonic() < until:
        job.progress(1, 2)
        time.sleep(0.02)


@jobs.handler("test.crash", title="Crash")
def crash(job: jobs.Running, payload: dict[str, Any]) -> None:
    """End the process at once, as a fault in a library does."""
    if payload["how"] == "exit":
        os._exit(3)
    os.kill(os.getpid(), getattr(signal, "SIGKILL", signal.SIGTERM))


@jobs.handler("test.crash_twice", title="Crash twice", retries=2, resumable=True)
def crash_twice(job: jobs.Running, payload: dict[str, Any]) -> int:
    """Succeed at the third start."""
    if job.attempt < 3:
        os._exit(3)
    return job.attempt


@jobs.handler("test.error", title="Fail")
def error(job: jobs.Running, payload: dict[str, Any]) -> None:
    """Raise an error, planned or not."""
    if payload["planned"]:
        raise jobs.JobFailedError(
            "The file has no pages.", next_step="Choose another file.", code="test.empty"
        )
    raise ValueError("the secret text of a customer")


@jobs.handler("test.tree", title="Start others")
def tree(job: jobs.Running, payload: dict[str, Any]) -> None:
    """Start a process that starts another one, leave files behind, and ignore every request to stop."""
    code = "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)']); time.sleep(600)"
    ignore = "import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
    subprocess.Popen([sys.executable, "-c", ignore + code])
    (job.folder / "left-behind.txt").write_text("temporary", encoding="utf-8")
    with tempfile.NamedTemporaryFile(delete=False) as other:
        job.in_engine(note, other.name)
    while True:
        try:
            time.sleep(0.05)
        except BaseException:
            continue


@jobs.handler("test.slow", title="Take too long", time_limit=timedelta(seconds=1))
def slow(job: jobs.Running, payload: dict[str, Any]) -> None:
    """Take longer than the limit."""
    time.sleep(60)


@jobs.handler("test.silent", title="Hang", silent_limit=timedelta(seconds=2))
def silent(job: jobs.Running, payload: dict[str, Any]) -> None:
    """Hang as a whole, so that not even the thread for the sign of life runs."""
    time.sleep(1)
    os.kill(os.getpid(), signal.SIGSTOP)  # type: ignore[attr-defined, unused-ignore]


@jobs.handler("test.flood", title="Tell a lot", on_end=ended.append)
def flood(job: jobs.Running, payload: dict[str, Any]) -> float:
    """Publish events and progress as fast as possible."""
    began = time.monotonic()
    for number in range(payload["events"]):
        events.publish("test.flood", {"number": number})
        for _ in range(10):
            job.progress(number, payload["events"])
    return time.monotonic() - began


@jobs.handler("test.core", title="Use the core")
def core(job: jobs.Running, payload: dict[str, Any]) -> dict[str, Any]:
    """Use everything that a job may use, and see what it may not do."""
    print("this must not disturb the talk with the engine")
    found: dict[str, Any] = {"is_job": bridge.is_job()}
    with artifacts.open(payload["digest"]) as file:
        found["read"] = file.read().decode()
    found["stored"] = artifacts.put(io.BytesIO(b"from a job"), "documents")
    found["greeting"] = registry.get(Hello).greet("Ada").message
    found["rows"] = sum(job.in_engine(numbers, 1000))
    found["first_rows"] = [
        number for number, _ in zip(job.in_engine(numbers, 100_000), range(3), strict=False)
    ]
    try:
        with db.session():
            pass
    except Exception as problem:
        found["database"] = getattr(problem, "code", "")
    try:
        job.in_engine(refuse)
    except RefusedError as problem:
        found["refused"] = [problem.code, problem.detail, problem.next_step]
    try:
        job.in_engine(lambda: None)
    except TypeError as problem:
        found["lambda"] = str(problem)
    with tempfile.NamedTemporaryFile() as temporary:
        found["temporary"] = Path(temporary.name).is_relative_to(job.folder)
    return found


@jobs.handler("test.calls", title="Wait for the engine")
def calls(job: jobs.Running, payload: dict[str, Any]) -> bool:
    """Wait for a slow function in the engine."""
    return job.in_engine(slow_call, 30.0)


@jobs.handler("test.who", title="Say who acts")
def who(job: jobs.Running, payload: dict[str, Any]) -> list[str | None]:
    found = [job.in_engine(who_acts), *set(job.in_engine(names))]
    if payload.get("start_another"):
        found.append(jobs.submit("test.who"))
    return found
