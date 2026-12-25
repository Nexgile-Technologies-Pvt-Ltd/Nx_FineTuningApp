"""Jobs for `test_key_taken_back.py`. A job is a process of its own, so they lie in a file that it can import."""

from __future__ import annotations

import time
from typing import Any

from nx_engine.core import artifacts, jobs


@jobs.handler("test.read_again", title="Read a file again and again", resumable=True)
def read_again(job: jobs.Running, payload: dict[str, Any]) -> dict[str, int]:
    """Saves its place after each round, so it can go on from there."""
    done = int(job.checkpoint or 0)
    while done < payload["rounds"]:
        with artifacts.open(payload["digest"]) as file:
            assert file.read() == payload["text"].encode()
        done += 1
        job.save(done)
        time.sleep(0.05)
    return {"rounds": done}


@jobs.handler("test.hold_on", title="Read once and hold on", parallel=2)
def hold_on(job: jobs.Running, payload: dict[str, Any]) -> None:
    """Has the content in its memory, and no place from which it could go on."""
    with artifacts.open(payload["digest"]) as file:
        content = file.read()
    until = time.monotonic() + payload["seconds"]
    while time.monotonic() < until:
        job.progress(len(content), None)
        time.sleep(0.05)
