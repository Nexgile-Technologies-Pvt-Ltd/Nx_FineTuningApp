"""A base model that is not on this computer yet: what the plan says about it, and the threads
that bring it before its run starts.

`catalogue` loads the files and checks them. Here is only who waits for them.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from pydantic import BaseModel, ConfigDict

from nx_engine.core.types import BigInt

LOADING = "downloading"
"""The code of a run that waits for its base model."""
LOADING_TEACHER_REASON = (
    "The base model and its teacher are being downloaded. The run starts by itself when both are "
    "here."
)
LOADING_REASON = "The base model is being downloaded. The run starts by itself when it is here."
SPEED_AFTER_S = 5.0
"""How long a download has to go before its time left means something (proposed)."""


class ModelLoading(BaseModel):
    """How far a download is."""

    model_config = ConfigDict(frozen=True)

    done_bytes: BigInt
    total_bytes: BigInt | None
    """None when nobody knows the size."""
    seconds_left: int | None


@dataclass
class Download:
    """One run that waits for its model."""

    stop: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    _seen: tuple[int, int] | None = None
    _first: tuple[float, int] | None = None
    _now: float = 0.0

    def report(self, done: int, total: int) -> None:
        self._now = time.monotonic()
        if self._first is None:
            self._first = (self._now, done)
        self._seen = (done, total)

    def next_model(self) -> None:
        """The speed of one download says nothing about the one after it."""
        self._seen = self._first = None

    def view(self) -> ModelLoading:
        if self._seen is None or self._first is None:
            return ModelLoading(done_bytes=0, total_bytes=None, seconds_left=None)
        done, total = self._seen
        began, had = self._first
        took, came = self._now - began, done - had
        left = None
        if took >= SPEED_AFTER_S and came > 0:
            left = round((total - done) * took / came)
        return ModelLoading(done_bytes=done, total_bytes=total or None, seconds_left=left)


class Downloads:
    """Those that go on now. One thread for each run, because they mostly wait for the network."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open: dict[str, Download] = {}

    def begin(self, run_id: str, work: Callable[[Download], None]) -> None:
        """Do `work` in a thread. A second call for the same run changes nothing."""

        def run() -> None:
            try:
                work(download)
            finally:
                with self._lock:
                    self._open.pop(run_id, None)

        with self._lock:
            if run_id in self._open:
                return
            download = self._open[run_id] = Download()
            download.thread = threading.Thread(target=run, name=f"load-for-{run_id}", daemon=True)
        download.thread.start()

    def view(self, run_id: str) -> ModelLoading | None:
        with self._lock:
            download = self._open.get(run_id)
        return download.view() if download else None

    def stop(self, run_id: str) -> bool:
        """Ask the thread of this run to stop, and wait until it has. False when there is none."""
        with self._lock:
            download = self._open.get(run_id)
        if download is None or download.thread is None:
            return False
        download.stop.set()
        download.thread.join()
        return True

    def stop_all(self) -> None:
        with self._lock:
            open_now = list(self._open)
        for run_id in open_now:
            self.stop(run_id)


def with_downloads(
    low: int | None, high: int | None, runs: Sequence[tuple[int | None, float | None]]
) -> tuple[int | None, int | None]:
    """The time from the first start to the last end, with the downloads. `runs` has the shortest
    time of each run and the seconds of its download.

    A download can go on while another run trains. So the shortest time is that of the slowest
    pair of a download and its run, and the longest is one thing after the other."""
    loads = [seconds or 0.0 for _, seconds in runs]
    if low is not None:
        pairs = [(own or 0) + load for (own, _), load in zip(runs, loads, strict=True)]
        low = round(max([low, *pairs]))
    if high is not None:
        high = round(high + sum(loads))
    return low, high
