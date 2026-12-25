"""The client: one object that holds the address and the key, and knows how to wait and to page."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from . import keys
from ._http import (
    Connection,
    Data,
    NotReached,
    NxError,
    Refused,
    Say,
    VersionMismatch,
    clean_address,
    same_release,
)

if TYPE_CHECKING:
    from .types import JobInfo

DEFAULT_ADDRESS = "http://127.0.0.1:17861"
ENDED = frozenset({"succeeded", "failed", "cancelled"})
PATIENCE = 3600.0
"""Seconds that a wait goes on without any answer from the app (proposed). A server may be updated meanwhile."""
_PAGE = 200
_SHORTEST, _LONGEST = 1.0, 10.0
"""Seconds between two looks. Long work is asked for less often."""
_MAYBE_THE_VERSION = frozenset(
    {"core.route_not_found", "core.method_not_allowed", "core.invalid_request"}
)


class DidNotSucceed(NxError):
    """Work has ended, and not well. `work` is the last state of the job or the run."""

    def __init__(self, title: str, work: Mapping[str, Any]) -> None:
        self.work = work
        reason = work.get("reason") or work.get("failure_reason") or work["state"]
        super().__init__(f"{title}: {reason}", next_step=work.get("next_step") or "")


class DecisionNeeded(Refused):
    """A person has to decide first. `nx.decisions.list(project_id)` has the question."""


class Client:
    """Everything that a script can do.

    `say` hears about slow work, for example `say=print`. The groups are `projects`, `lines`,
    `documents`, `datasets`, `training`, `versions`, `tests`, `decisions` and `jobs`. For all
    other routes in the reference there are `call` and `pages`.
    """

    def __init__(
        self,
        address: str | None = None,
        *,
        key: str | None = None,
        say: Say | None = None,
        timeout: float = 120,
        patience: float = PATIENCE,
    ) -> None:
        from .groups import (  # they need this module first
            Datasets,
            Decisions,
            Documents,
            Jobs,
            Lines,
            Projects,
            Tests,
            Training,
            Versions,
        )

        address = clean_address(address or os.environ.get("NX_API_URL") or DEFAULT_ADDRESS)
        self._connection = Connection(address, key or keys.find(address), timeout=timeout)
        self.say: Say = say or (lambda text: None)
        self._patience = patience
        self.projects, self.lines = Projects(self), Lines(self)
        self.documents, self.datasets = Documents(self), Datasets(self)
        self.training, self.versions = Training(self), Versions(self)
        self.tests, self.decisions, self.jobs = Tests(self), Decisions(self), Jobs(self)

    def __repr__(self) -> str:
        return f"Client({self.address!r})"

    @property
    def address(self) -> str:
        return self._connection.address

    # --- calls -------------------------------------------------------------------------------

    def call(
        self,
        method: str,
        path: str,
        /,  # so that a route may have a question with these names
        body: object = None,
        *,
        data: Data | None = None,
        save_to: str | Path | None = None,
        **query: object,
    ) -> Any:
        """Send one call and return the answer: `nx.call("GET", "/projects", archived=True)`.

        `path` is the address in the reference without `/api/v1`. `body` is sent as JSON, and
        `data` as it is: bytes, or a file that you opened to read. When the app is busy, this waits
        as long as the app says.
        """
        file = Path(save_to) if save_to else None
        try:
            return self._connection.call(method, path, body, data=data, query=query, save_to=file)
        except Refused as error:
            if error.code in _MAYBE_THE_VERSION:
                server = self.server_version()
                if not same_release(server):
                    raise VersionMismatch(server, error) from None
            if error.code == "registry.gate_open":
                raise DecisionNeeded(
                    error.status, error.code, error.detail, error.next_step
                ) from None
            raise

    def pages(self, path: str, /, **query: object) -> Iterator[Any]:
        """Go through a long list. The next page is asked for when you get there."""
        cursor: str | None = None
        while True:
            asked: dict[str, Any] = {"limit": _PAGE, **query, "cursor": cursor}
            page = self.call("GET", path, **asked)
            yield from page["items"]
            cursor = page["next_cursor"]
            if cursor is None:
                return

    def server_version(self) -> str:
        """The version of the app that answers. It fits when the first two numbers are the same."""
        return str(self._connection.call("GET", "/core/health")["version"])

    # --- waiting -----------------------------------------------------------------------------

    def wait(
        self,
        path: str,
        part: str | None = None,
        *,
        until: Callable[[Any], bool] = lambda work: work["state"] in ENDED,
    ) -> Any:
        """Ask until the work at this address has ended, and return the last answer.

        A broken connection does not end the wait, because the work goes on without it. `part` is
        the part of the answer that has the state. `until` says when it is enough.
        """
        said, pause = "", _SHORTEST
        while True:
            answer = self.ask_patiently(path)
            now = answer[part] if part else answer
            if until(now):
                return now
            if "state" in now and said != (said := _progress(now)):
                self.say(said)
            time.sleep(pause)
            pause = min(pause * 1.2, _LONGEST)

    def ask_patiently(self, path: str) -> Any:
        """Read something. While nothing answers, try again for as long as `patience` says."""
        until, pause = time.monotonic() + self._patience, _SHORTEST
        lost = False
        while True:
            try:
                answer = self.call("GET", path)
            except NotReached as error:
                if time.monotonic() + pause > until:
                    raise
                if not lost:
                    self.say(f"{error.detail} The work goes on, and so does this wait.")
                lost = True
                time.sleep(pause)
                pause = min(pause * 2, _LONGEST)
            else:
                if lost:
                    self.say("The app answers again.")
                return answer

    def wait_for_job(self, job_id: str) -> JobInfo:
        """Slow work is a job. Wait for its end. Raises `DidNotSucceed` when it did not end well."""
        job = self.wait(f"/core/jobs/{job_id}")
        if job["state"] != "succeeded":
            raise DidNotSucceed(job["title"], job)
        return cast("JobInfo", job)


def _progress(work: Mapping[str, Any]) -> str:
    title = work.get("title") or work.get("name") or "Work"
    done, total = (
        work.get("done", work.get("cases_done")),
        work.get("total", work.get("cases_total")),
    )
    text = f"{title}: {work['state']}"
    return f"{text}, {done} of {total}" if done is not None and total else text
