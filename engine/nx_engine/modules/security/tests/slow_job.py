"""Jobs for tests: one works until the test lets it end, the other says what it reaches."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from nx_engine.core import db, jobs
from nx_engine.core.bridge import in_engine
from nx_engine.modules.security.identity import who


@jobs.handler("security.wait_for_test", title="Wait for the test")
def wait_for_test(job: jobs.Running, payload: dict[str, Any]) -> None:
    while not Path(payload["until"]).exists():
        job.stopping  # noqa: B018 - raises when somebody cancels
        time.sleep(0.02)


@jobs.handler("security.look_around", title="Look around")
def look_around(job: jobs.Running, payload: dict[str, Any]) -> Any:
    return what_it_reaches()


@in_engine
def what_it_reaches() -> dict[str, Any]:
    with db.read_session() as session:
        lines = session.scalars(sa.text("SELECT project_id FROM projects_lines")).all()
    return {"who": who.current().name, "projects": sorted(lines)}
