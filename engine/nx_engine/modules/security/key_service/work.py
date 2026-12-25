"""What has to stop when the key of the server is locked, because it has data or the key in its own memory:
running jobs and model servers. When the key is there again, they go on.

What was stopped is written down first, so that a restart in between loses nothing.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from typing import Any, Final

import sqlalchemy as sa

from nx_engine.contracts.serving import Serving
from nx_engine.core import jobs, registry
from nx_engine.core.errors import AppError
from nx_engine.core.jobs import Job, JobState
from nx_engine.core.registry import ModuleNotAvailableError
from nx_engine.core.types import MAX_PAGE_SIZE, PageRequest
from nx_engine.modules.security.models import Sessions, SettingRow

_log = logging.getLogger(__name__)

TO_SAVE: Final = 30.0
"""Seconds in which a job can save its place. Then it is ended (proposed)."""
_LOOK: Final = 0.5
_STOPPED: Final = "server.stopped_work"
_WHY: Final = "The key of this server is locked."


class Work:
    def __init__(self, sessions: Sessions, to_save: float = TO_SAVE) -> None:
        self._sessions = sessions
        self._to_save = to_save

    def stop(self) -> None:
        """Returns when no job runs any more. New ones cannot start without the key."""
        stopped = self._stopped()
        self._stop_models(stopped)
        until = time.monotonic() + self._to_save
        while running := self._running():
            for job in running:
                if job.id in stopped["ended"]:
                    continue
                if not job.can_pause or time.monotonic() >= until:
                    stopped["ended"].append(job.id)
                    self._save(stopped)
                    self._try(lambda job=job: jobs.cancel(job.id))  # type: ignore[misc]
                elif job.id not in stopped["paused"]:
                    stopped["paused"].append(job.id)
                    self._save(stopped)
                    self._try(lambda job=job: jobs.pause(job.id))  # type: ignore[misc]
            time.sleep(_LOOK)

    def go_on(self) -> int:
        """Start again what `stop` has stopped, and nothing that a person has stopped. Returns how much."""
        stopped = self._stopped()
        if not any(stopped.values()):
            return 0
        for job_id in {*stopped["paused"], *stopped["ended"]}:
            self._try(lambda job_id=job_id: _go_on(job_id))  # type: ignore[misc]
        if stopped["lines"] and (serving := _serving()):
            for line_id, version_id in stopped["lines"].items():
                self._try(
                    lambda line=line_id, version=version_id: serving.switch(  # type: ignore[misc]
                        line, version, reason="The key of this server is there again."
                    )
                )
        self._save(None)
        return len({*stopped["paused"], *stopped["ended"], *stopped["lines"]})

    def _stop_models(self, stopped: dict[str, Any]) -> None:
        serving = _serving()
        if serving is None:
            return
        for route in serving.routes():
            stopped["lines"][route.line_id] = route.version_id
            self._save(stopped)
            self._try(lambda line=route.line_id: serving.take_down(line, reason=_WHY))  # type: ignore[misc]
        for endpoint in serving.endpoints():
            self._try(lambda it=endpoint.id: serving.stop(it))  # type: ignore[misc]

    @staticmethod
    def _running() -> list[Job]:
        page = PageRequest(limit=MAX_PAGE_SIZE)
        return list(jobs.find(page, states=[JobState.RUNNING]).items)

    @staticmethod
    def _try(step: Callable[[], object]) -> None:
        """One that does not stop, or has just ended by itself, must not keep the others running."""
        try:
            step()
        except Exception as error:
            level = logging.INFO if isinstance(error, AppError) else logging.WARNING
            _log.log(level, "A part of the work did not follow the key: %s", type(error).__name__)

    def _stopped(self) -> dict[str, Any]:
        with self._sessions.read_session() as session:
            row = session.get(SettingRow, _STOPPED)
            return json.loads(row.value) if row else {"paused": [], "ended": [], "lines": {}}

    def _save(self, stopped: dict[str, Any] | None) -> None:
        with self._sessions.session() as session:
            if stopped is None:
                session.execute(sa.delete(SettingRow).where(SettingRow.name == _STOPPED))
            else:
                session.merge(SettingRow(name=_STOPPED, value=json.dumps(stopped)))


def _go_on(job_id: str) -> None:
    state = jobs.get(job_id).state
    if state is JobState.PAUSED:
        jobs.resume(job_id)
    elif state is JobState.CANCELLED:
        jobs.start_again(job_id)


def _serving() -> Serving | None:
    try:
        return registry.get(Serving)
    except ModuleNotAvailableError:
        return None
