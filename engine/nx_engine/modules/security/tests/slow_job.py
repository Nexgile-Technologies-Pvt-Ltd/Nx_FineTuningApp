"""A job that works until the test lets it end."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from nx_engine.core import jobs


@jobs.handler("security.wait_for_test", title="Wait for the test")
def wait_for_test(job: jobs.Running, payload: dict[str, Any]) -> None:
    while not Path(payload["until"]).exists():
        job.stopping  # noqa: B018 - raises when somebody cancels
        time.sleep(0.02)
