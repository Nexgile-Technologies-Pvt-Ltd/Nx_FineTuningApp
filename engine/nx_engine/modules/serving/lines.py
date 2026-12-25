"""Which version of each model line answers real users, and how another one takes over (SRV-4).

A switch starts the new version beside the old one, asks it a question, and only then moves
the traffic. The old version stays loaded for a while, so going back takes a moment.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from nx_engine.contracts.projects import (
    ActiveRun,
    Build,
    LineAction,
    LineBlocker,
    LineEvent,
    LineHolding,
    Outcome,
    Projects,
    ProjectsError,
    Stage,
    StageState,
    StageStatus,
    Trigger,
    TriggerKind,
)
from nx_engine.contracts.registry import (
    Registry,
    RegistryError,
    Version,
    VersionStatus,
)
from nx_engine.contracts.security import THE_APP, Actor, ActorKind, Security
from nx_engine.contracts.serving import (
    ROUTE_CHANGED_TOPIC,
    Endpoint,
    EndpointNotFoundError,
    EndpointState,
    ModelNotFoundError,
    ModelRef,
    NoRollbackError,
    NotEnoughMemoryError,
    NotReleasedError,
    Purpose,
    Route,
    ServingError,
    Switch,
    SwitchNotFoundError,
    SwitchRunningError,
    SwitchState,
)
from nx_engine.core.errors import AppError
from nx_engine.core.ids import new_id
from nx_engine.modules.serving.models import (
    FormRow,
    GuardHitRow,
    GuardrailsRow,
    LineRow,
    OutsideRow,
    ScalingRow,
    SwitchRow,
)

log = logging.getLogger(__name__)

KEEP = timedelta(minutes=30)
"""How long the old version stays loaded for a quick way back (proposed)."""
HAND_OVER = timedelta(minutes=2)
"""How long a version that was rolled back stays (proposed). The gateway asks for the new
route every few seconds, and nobody goes back to this one."""
BREAK_PATIENCE = 60.0
"""Seconds that running answers get when the old version must stop first (proposed)."""
CLOSED = "The app was closed during the switch. The traffic stayed where it was."

_RUNNING = (SwitchState.WAITING, SwitchState.STARTING, SwitchState.CHECKING)

type Sessions = Callable[[], AbstractContextManager[Session]]


class Servers(Protocol):
    """What a line needs from the model servers."""

    def start(self, model_ref: ModelRef, purpose: Purpose) -> Endpoint: ...
    def wait_until_ready(self, endpoint_id: str, timeout: timedelta | None = None) -> Endpoint: ...
    def get(self, endpoint_id: str) -> Endpoint: ...
    def endpoints(self) -> Sequence[Endpoint]: ...
    def end(self, endpoint_id: str, reason: str, *, patience: float = ...) -> Endpoint: ...
    def open_requests(self, endpoint_id: str) -> int: ...
    def memory_of(self, endpoint_id: str) -> int: ...
    def unlike_tests(self, endpoint_id: str) -> str | None:
        """What is not as in its tests, such as the device. None when nothing is."""
        ...

    def wait_for_guardrails(self, line_id: str) -> None:
        """Raises StartFailedError when no answer could get through."""
        ...


@dataclass(slots=True)
class _Kept:
    """The version that was live before, still loaded."""

    version_id: str
    endpoint_id: str
    until: datetime


@dataclass(slots=True, kw_only=True)
class _Job:
    """A switch that has not ended."""

    id: str
    line_id: str
    version: Version
    is_rollback: bool
    allow_break: bool
    actor: Actor
    because: str | None
    had_break: bool = False


class _NeedsConsent(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Lines:
    """Also the `LineParticipant` and the `BuildParticipant` of this module."""

    module = "serving"
    stages = (Stage.SERVE,)

    def __init__(
        self,
        servers: Servers,
        *,
        session: Sessions,
        read_session: Sessions,
        versions: Callable[[], Registry],
        projects: Callable[[], Projects],
        security: Callable[[], Security],
        publish: Callable[[str, dict[str, object]], None],
        check: Callable[[Endpoint], None],
        clock: Callable[[], datetime],
        builds: Callable[[str], Sequence[Build]] = lambda line_id: (),
        outside: Callable[[str], tuple[int, int]] = lambda line_id: (0, 0),
        keep: timedelta = KEEP,
        hand_over: timedelta = HAND_OVER,
        look_every: float = 1.0,
    ) -> None:
        self._servers = servers
        self._session = session
        self._read_session = read_session
        self._versions = versions
        self._projects = projects
        self._security = security
        self._publish = publish
        self._check = check
        self._clock = clock
        self._builds = builds
        self._outside = outside
        """How many copies at other places are in the list, and how many of them are still there."""
        self._keep = keep
        self._hand_over = hand_over
        self._look_every = look_every
        self._changed = threading.Condition()
        """Guards what follows. Nothing slow happens while it is held."""
        self._live: dict[str, str] = {}
        """The endpoint of each line."""
        self._kept: dict[str, _Kept] = {}
        self._problems: dict[str, ServingError] = {}
        """Why the live version of a line does not run."""
        self._queues: dict[str, deque[_Job]] = {}
        """The first one of each queue is running."""
        self._watcher: threading.Thread | None = None
        self._closing = False

    # --- the life of the app ---

    def forget_unfinished(self) -> None:
        """A switch from before the app was closed did not move the traffic."""
        with self._session() as session:
            rows = session.scalars(select(SwitchRow).where(SwitchRow.state.in_(_RUNNING)))
            for row in rows:
                row.state, row.reason = SwitchState.FAILED, CLOSED
                row.next_step = "Start the switch again."
                row.ended_at = self._clock()

    def bring_back(self) -> None:
        """Start the live version of every line again. Called when the app starts."""
        with self._read_session() as session:
            rows = session.execute(
                select(LineRow.line_id, LineRow.version_id).where(LineRow.version_id.is_not(None))
            ).all()
        for line_id, version_id in rows:
            if version_id is not None:
                self._bring_back(line_id, version_id)

    def _bring_back(self, line_id: str, version_id: str) -> None:
        with self._changed:
            if line_id in self._live or self._closing:
                return
        try:
            endpoint = self._servers.start(ModelRef.version(version_id), Purpose.PRODUCTION)
        except (ServingError, AppError) as error:
            problem = _as_serving_error(error)
            with self._changed:
                self._problems[line_id] = problem
            log.warning("The live version of a model line does not run: %s", problem.detail)
            return
        with self._changed:
            self._live[line_id] = endpoint.id
            self._problems.pop(line_id, None)
        self._tell(line_id)

    def close(self) -> None:
        with self._changed:
            self._closing = True
            self._changed.notify_all()

    # --- what is live ---

    def route(self, line_id: str) -> Route | None:
        with self._read_session() as session:
            row = session.get(LineRow, line_id)
            if row is None or row.version_id is None:
                return None
            return self._route(row)

    def routes(self) -> list[Route]:
        with self._read_session() as session:
            rows = session.scalars(select(LineRow).where(LineRow.version_id.is_not(None)))
            return [found for row in rows if (found := self._route(row))]

    def _route(self, row: LineRow) -> Route | None:
        assert row.version_id is not None
        with self._changed:
            endpoint_id = self._live.get(row.line_id)
            kept = self._kept.get(row.line_id)
        endpoint = self._endpoint(endpoint_id)
        if endpoint is None:
            return None
        is_ready = kept is not None and kept.version_id == row.previous_version_id
        return Route(
            line_id=row.line_id,
            version_id=row.version_id,
            endpoint=endpoint,
            changed_at=row.changed_at,
            revision=row.revision,
            previous_version_id=row.previous_version_id,
            previous_ready_until=kept.until if kept and is_ready else None,
        )

    def problem(self, line_id: str) -> ServingError | None:
        """Why the live version of this line does not run, when it does not."""
        with self._changed:
            return self._problems.get(line_id)

    def live_version(self, line_id: str) -> str | None:
        """Also when it does not run."""
        with self._read_session() as session:
            row = session.get(LineRow, line_id)
            return row.version_id if row else None

    def is_live(self, endpoint_id: str) -> bool:
        with self._changed:
            return endpoint_id in self._live.values()

    def _endpoint(self, endpoint_id: str | None) -> Endpoint | None:
        try:
            return self._servers.get(endpoint_id) if endpoint_id else None
        except EndpointNotFoundError:
            return None

    # --- what a person asks for ---

    def switch(
        self,
        line_id: str,
        version_id: str,
        *,
        allow_break: bool = False,
        reason: str | None = None,
    ) -> Switch:
        try:
            version = self._versions().get(version_id)
        except RegistryError as error:
            raise ModelNotFoundError(error.detail, next_step=error.next_step) from None
        if version.line_id != line_id:
            raise ServingError(
                f"{version.name} belongs to another model line.",
                next_step="Choose a version of this model line.",
            )
        self._require_writable(line_id)
        self._require_release(version)
        return self._ask(
            line_id,
            version,
            is_rollback=version.status is VersionStatus.ROLLBACK_TARGET,
            allow_break=allow_break,
            because=reason,
        )

    def rollback(self, line_id: str, *, reason: str | None = None) -> Switch:
        self._require_writable(line_id)
        with self._changed:
            if self._queues.get(line_id):
                raise SwitchRunningError("This model line is switching to another version now.")
        with self._read_session() as session:
            row = session.get(LineRow, line_id)
            wanted = row.previous_version_id if row else None
        possible = self.way_back(line_id)
        if possible is None:
            raise NoRollbackError(
                "No earlier version of this model line can take over. Each one was removed, is "
                "damaged, or is not released any more."
                if wanted
                else "There is no earlier version of this model line."
            )
        if wanted is not None and possible.id != wanted:
            raise NoRollbackError(
                f"{self._name(wanted)} cannot take over any more. The next possible version is "
                f"{possible.name}.",
                next_step=f"Switch to {possible.name}, if that is the one you want.",
                version_id=possible.id,
            )
        return self._ask(line_id, possible, is_rollback=True, allow_break=True, because=reason)

    def way_back(self, line_id: str) -> Version | None:
        """The version that was live last and may still answer real users."""
        registry = self._versions()
        found = registry.rollback_target(line_id)
        others = registry.list_versions(line_id, statuses=(VersionStatus.ROLLBACK_TARGET,)).items
        for version in (*([found] if found else []), *others):
            if registry.can_serve(version.id).allowed:
                return version
        return None

    def take_down(self, line_id: str, *, reason: str | None = None) -> None:
        self._require_writable(line_id)
        with self._changed:
            if self._queues.get(line_id):
                raise SwitchRunningError("This model line is switching to another version now.")
        actor = self._security().identity.current()
        why = reason or "Taken down by hand."
        with self._session() as session:
            row = session.get(LineRow, line_id)
            if row is None or row.version_id is None:
                return
            version = self._versions().get(row.version_id)
            if version.status is VersionStatus.LIVE:
                self._set_status(version, VersionStatus.ROLLBACK_TARGET, why, actor)
            row.previous_version_id, row.version_id = row.version_id, None
            row.revision += 1
            row.changed_at = self._clock()
            self._security().audit.record(
                "serving.line_taken_down",
                "model_line",
                line_id,
                {"version_id": version.id, "reason": reason},
                project_id=version.project_id,
                actor=actor,
                session=session,
            )
        with self._changed:
            endpoints = [self._live.pop(line_id, None)]
            if kept := self._kept.pop(line_id, None):
                endpoints.append(kept.endpoint_id)
            self._problems.pop(line_id, None)
        self._tell(line_id)
        self._log(
            line_id,
            LineEvent(
                stage=Stage.SERVE,
                summary=f"{version.name} does not answer real users any more.",
                trigger=trigger_of(actor),
                reason=reason,
            ),
        )
        for endpoint_id in filter(None, endpoints):
            # In the background, because a running answer may take its time.
            threading.Thread(
                target=self._end,
                args=(endpoint_id, "The model line was taken down.", BREAK_PATIENCE),
                daemon=True,
            ).start()

    def get_switch(self, switch_id: str) -> Switch:
        with self._read_session() as session:
            row = session.get(SwitchRow, switch_id)
            if row is None:
                raise SwitchNotFoundError(f"There is no switch with the ID {switch_id}.")
            return _switch(row)

    def switches(self, line_id: str, limit: int = 20) -> list[Switch]:
        """Newest first."""
        with self._read_session() as session:
            rows = session.scalars(
                select(SwitchRow)
                .where(SwitchRow.line_id == line_id)
                .order_by(SwitchRow.started_at.desc(), SwitchRow.id.desc())
                .limit(limit)
            )
            return [_switch(row) for row in rows]

    def running_switch(self, line_id: str) -> Switch | None:
        with self._changed:
            queue = self._queues.get(line_id)
            first = queue[0].id if queue else None
        return self.get_switch(first) if first else None

    def _require_writable(self, line_id: str) -> None:
        try:
            self._projects().require_writable(line_id)
        except ProjectsError as error:
            raise ServingError(error.detail, next_step=error.next_step) from None

    def _require_release(self, version: Version) -> None:
        check = self._versions().can_serve(version.id)
        if not check.allowed:
            raise NotReleasedError(" ".join(check.reasons), next_step=check.next_step)

    # --- a switch ---

    def _ask(
        self,
        line_id: str,
        version: Version,
        *,
        is_rollback: bool,
        allow_break: bool,
        because: str | None,
    ) -> Switch:
        actor = self._security().identity.current()
        with self._changed:
            if self._closing:
                raise ServingError("The app is closing.", next_step="Start the app again.")
            queue = self._queues.setdefault(line_id, deque())
            if queue and queue[-1].version.id == version.id:
                same = queue[-1]  # Asked twice, for example with a double click.
                same.allow_break = same.allow_break or allow_break
                return self.get_switch(same.id)
            job = _Job(
                id=new_id(),
                line_id=line_id,
                version=version,
                is_rollback=is_rollback,
                allow_break=allow_break,
                actor=actor,
                because=because,
            )
            with self._session() as session:
                row = SwitchRow(
                    id=job.id,
                    line_id=line_id,
                    from_version_id=self.live_version(line_id),
                    to_version_id=version.id,
                    is_rollback=is_rollback,
                    allow_break=allow_break,
                    had_break=False,
                    state=SwitchState.WAITING if queue else SwitchState.STARTING,
                    asked_by=actor.name,
                    asked_because=because,
                    started_at=self._clock(),
                )
                session.add(row)
                session.flush()
                asked = _switch(row)
            queue.append(job)
            if len(queue) == 1:
                threading.Thread(
                    target=self._work, args=(line_id,), name="switch", daemon=True
                ).start()
        return asked

    def _work(self, line_id: str) -> None:
        """One switch after the other, until nobody waits any more."""
        while True:
            with self._changed:
                job = self._queues[line_id][0]
            try:
                self._run(job)
            except Exception:
                log.exception("A switch broke off")
                self._end_switch(job, SwitchState.FAILED, ServingError("Something went wrong."))
            with self._changed:
                queue = self._queues[line_id]
                queue.popleft()
                self._changed.notify_all()
                if not queue:
                    del self._queues[line_id]
                    return

    def _run(self, job: _Job) -> None:
        self._note(job, SwitchState.STARTING)
        self._log(job.line_id, self._event(job, Outcome.STARTED))
        already = {e.id for e in self._servers.endpoints()}
        with self._changed:
            live, kept = self._live.get(job.line_id), self._kept.get(job.line_id)
        endpoint = None
        try:
            endpoint = self._start(job)
            self._servers.wait_until_ready(endpoint.id)
            if endpoint.id == live:
                self._end_switch(job, SwitchState.DONE)  # It is live already.
                return
            if kept is None or endpoint.id != kept.endpoint_id:
                # A version that was live until now needs no question.
                self._note(job, SwitchState.CHECKING)
                self._check(endpoint)
                if not job.is_rollback:
                    self._servers.wait_for_guardrails(job.line_id)
            self._move(job, endpoint)
        except _NeedsConsent as consent:
            self._end_switch(job, SwitchState.NEEDS_CONSENT, ServingError(consent.reason))
        except Exception as error:
            problem = _as_serving_error(error)
            if endpoint is not None and endpoint.id not in already:
                self._end(endpoint.id, problem.detail)
            if job.had_break:
                self._go_back(job.line_id)
            self._end_switch(job, SwitchState.FAILED, problem)

    def _start(self, job: _Job) -> Endpoint:
        ref = ModelRef.version(job.version.id)
        try:
            return self._servers.start(ref, Purpose.PRODUCTION)
        except NotEnoughMemoryError as error:
            problem = error
        with self._changed:
            kept = self._kept.pop(job.line_id, None)
            old = self._live.get(job.line_id)
        if kept is not None:
            # A quick way back is worth less than a switch without a break.
            self._end(kept.endpoint_id, "It made room for another version.")
            try:
                return self._servers.start(ref, Purpose.PRODUCTION)
            except NotEnoughMemoryError as error:
                problem = error
        missing = problem.missing_bytes
        if old is None or missing is None or missing > self._servers.memory_of(old):
            raise problem
        if not job.allow_break:
            raise _NeedsConsent(self._about_the_break(job, old))
        job.had_break = True
        with self._changed:
            self._live.pop(job.line_id, None)
        self._tell(job.line_id)
        self._end(old, f"It made room for {job.version.name}.", BREAK_PATIENCE)
        return self._servers.start(ref, Purpose.PRODUCTION)

    def _about_the_break(self, job: _Job, old: str) -> str:
        now = self._servers.get(old)
        took = (now.ready_at - now.created_at).total_seconds() if now.ready_at else 0
        example = f" {now.model_name} needed {_duration(took)} for that." if took >= 1 else ""
        return (
            f"There is not enough memory for both versions. {now.model_name} has to stop first, "
            f"and nobody gets an answer until {job.version.name} has loaded.{example}"
        )

    def _go_back(self, line_id: str) -> None:
        """After a break the old version is not there any more, so it is loaded again."""
        if version_id := self.live_version(line_id):
            self._bring_back(line_id, version_id)

    def _move(self, job: _Job, endpoint: Endpoint) -> None:
        """From here on, new requests go to the new version."""
        now = self._clock()
        registry = self._versions()
        self._require_release(job.version)  # A release can end while a model loads.
        with self._session() as session:
            row = session.get(LineRow, job.line_id)
            before = row.version_id if row else None
            live = registry.live(job.line_id)
            if live is None or live.id != job.version.id:
                self._set_status(
                    job.version,
                    VersionStatus.LIVE,
                    job.because or ("Rolled back." if job.is_rollback else "Switched on."),
                    job.actor,
                    replaces=live.id if live else None,
                )
            back = registry.rollback_target(job.line_id)
            if row is None:
                # Complete, because the registry reads in the same transaction.
                row = LineRow(line_id=job.line_id, revision=0, changed_at=now)
                session.add(row)
            row.version_id = job.version.id
            if before != job.version.id:
                row.previous_version_id = back.id if back else None
            row.revision += 1
            row.changed_at = now
            self._security().audit.record(
                "serving.rolled_back" if job.is_rollback else "serving.switched",
                "model_line",
                job.line_id,
                {
                    "from_version_id": before,
                    "to_version_id": job.version.id,
                    "had_break": job.had_break,
                    "reason": job.because,
                },
                project_id=job.version.project_id,
                actor=job.actor,
                session=session,
            )
        self._hand_over_to(job, endpoint, before, now)
        self._end_switch(
            job, SwitchState.DONE, unlike_tests=self._servers.unlike_tests(endpoint.id)
        )
        self._tell(job.line_id)

    def _hand_over_to(
        self, job: _Job, endpoint: Endpoint, before: str | None, now: datetime
    ) -> None:
        """The old version finishes its answers, and stays for a quick way back."""
        with self._changed:
            old = self._live.get(job.line_id)
            kept = self._kept.pop(job.line_id, None)
            self._live[job.line_id] = endpoint.id
            self._problems.pop(job.line_id, None)
            if old and before and old != endpoint.id:
                self._kept[job.line_id] = _Kept(
                    version_id=before,
                    endpoint_id=old,
                    until=now + (self._hand_over if job.is_rollback else self._keep),
                )
            if self._kept and self._watcher is None:
                self._watcher = threading.Thread(target=self._watch, name="lines", daemon=True)
                self._watcher.start()
        if kept and kept.endpoint_id != endpoint.id:
            self._end(kept.endpoint_id, "A newer version is kept for the way back.")

    def _set_status(
        self,
        version: Version,
        status: VersionStatus,
        reason: str,
        actor: Actor,
        *,
        replaces: str | None = None,
    ) -> None:
        self._versions().set_status(
            version.id, status, reason=reason, actor=actor, replaces=replaces
        )

    def _watch(self) -> None:
        """Ends the versions that were kept, when their time is over and nobody uses them."""
        while True:
            with self._changed:
                self._changed.wait(self._look_every)
                if not self._kept or self._closing:
                    self._watcher = None
                    return
                now = self._clock()
                over = [(line, kept) for line, kept in self._kept.items() if kept.until <= now]
            for line_id, kept in over:
                if self._is_used(kept.endpoint_id):
                    continue  # A long answer ends on the version where it began.
                with self._changed:
                    if self._kept.get(line_id) is not kept:
                        continue
                    del self._kept[line_id]
                self._end(kept.endpoint_id, "The time for a quick way back is over.")
                self._tell(line_id)

    def _is_used(self, endpoint_id: str) -> bool:
        try:
            return self._servers.open_requests(endpoint_id) > 0
        except EndpointNotFoundError:
            return False

    def _end(self, endpoint_id: str, reason: str, patience: float = 5.0) -> None:
        try:
            self._servers.end(endpoint_id, reason, patience=patience)
        except EndpointNotFoundError:
            pass
        except Exception:
            log.exception("A model server could not be stopped")

    # --- notes ---

    def _note(self, job: _Job, state: SwitchState) -> None:
        with self._session() as session:
            row = session.get(SwitchRow, job.id)
            if row is not None:
                row.state, row.had_break = state, job.had_break
        self._tell(job.line_id)

    def _end_switch(
        self,
        job: _Job,
        state: SwitchState,
        problem: ServingError | None = None,
        *,
        unlike_tests: str | None = None,
    ) -> None:
        with self._session() as session:
            row = session.get(SwitchRow, job.id)
            if row is None:
                return  # The model line was deleted meanwhile.
            row.state, row.had_break, row.ended_at = state, job.had_break, self._clock()
            row.reason = problem.detail if problem else None
            if state is SwitchState.NEEDS_CONSENT:
                row.next_step = "Allow a short break, or stop another model first."
            else:
                row.next_step = problem.next_step if problem else None
        if state is SwitchState.NEEDS_CONSENT:
            self._log(
                job.line_id,
                self._event(job, Outcome.CANCELLED, row.reason, "waits for a decision"),
            )
        elif state is SwitchState.FAILED:
            self._log(job.line_id, self._event(job, Outcome.FAILED, row.reason))
        else:
            self._log(job.line_id, self._event(job, Outcome.SUCCEEDED, unlike_tests))
        self._tell(job.line_id)

    def _event(
        self, job: _Job, outcome: Outcome, reason: str | None = None, words: str | None = None
    ) -> LineEvent:
        what = f"{'Rollback' if job.is_rollback else 'Switch'} to {job.version.name}"
        after = {
            Outcome.STARTED: "started",
            Outcome.SUCCEEDED: "is done: it answers real users now",
            Outcome.FAILED: "failed, so the traffic did not move",
        }
        return LineEvent(
            stage=Stage.SERVE,
            summary=f"{what} {words or after[outcome]}.",
            trigger=trigger_of(job.actor),
            outcome=outcome,
            run_id=job.id,
            result_path=f"/serving/live/{job.line_id}",
            reason=reason,
            details={"version_id": job.version.id, "had_break": job.had_break},
        )

    def _log(self, line_id: str, event: LineEvent) -> None:
        """The run log is a report. When it fails, the traffic must still move."""
        try:
            self._projects().log(line_id, event)
        except (ProjectsError, AppError) as error:
            log.warning("The run log did not take an entry: %s", type(error).__name__)

    def _tell(self, line_id: str) -> None:
        self._publish(ROUTE_CHANGED_TOPIC, {"line_id": line_id})

    def _name(self, version_id: str) -> str:
        try:
            return self._versions().get(version_id).name
        except RegistryError:
            return "The version before this one"

    # --- for `projects` ---

    def stage_status(self, line_id: str, stage: Stage) -> StageStatus:
        with self._read_session() as session:
            row = session.get(LineRow, line_id)
            version_id = row.version_id if row else None
            changed_at = row.changed_at if row else None
        name = self._name(version_id) if version_id else ""
        running = self.running_switch(line_id)
        endpoint = self._endpoint(self._live.get(line_id))
        problem = self.problem(line_id)
        next_step = None
        if running is not None:
            state = StageState.RUNNING
            reason = f"Switching to {self._name(running.to_version_id)}."
        elif not version_id:
            state = StageState.NOT_STARTED
            reason = "No version answers real users."
            next_step = "Release a version, then switch it on."
        elif problem is not None or endpoint is None or endpoint.state is EndpointState.FAILED:
            state = StageState.FAILED
            why = problem.detail if problem else endpoint.reason if endpoint else None
            reason = f"{name} does not run. {why or ''}".strip()
            next_step = "Start it again, or switch to another version."
        else:
            state = StageState.DONE
            reason = f"{name} answers real users."
        return StageStatus(
            stage=stage,
            state=state,
            reason=reason,
            next_step=next_step,
            screen_path=f"/serving/live/{line_id}",
            changed_at=changed_at,
            active_runs=[ActiveRun(run_id=running.id, name=reason, started_at=running.started_at)]
            if running
            else [],
        )

    def blockers(self, line_id: str, action: LineAction) -> Sequence[LineBlocker]:
        if self.running_switch(line_id):
            return [
                LineBlocker(
                    reason="This line is switching to another version.",
                    next_step=SwitchRunningError.next_step,
                )
            ]
        if version_id := self.live_version(line_id):
            return [
                LineBlocker(
                    reason=f"{self._name(version_id)} answers real users.",
                    next_step="Take the line down on the screen “Live versions” first.",
                )
            ]
        if there := self._outside(line_id)[1]:
            count = "One copy" if there == 1 else f"{there} copies"
            return [
                LineBlocker(
                    reason=f"{count} of its versions can still be at another place.",
                    next_step="Remove it on the screen “Other places” first."
                    if there == 1
                    else "Remove them on the screen “Other places” first.",
                )
            ]
        return []

    def builds(self, line_id: str) -> Sequence[Build]:
        return self._builds(line_id)

    def holdings(self, line_id: str) -> Sequence[LineHolding]:
        with self._read_session() as session:
            count = session.scalar(
                select(func.count()).select_from(SwitchRow).where(SwitchRow.line_id == line_id)
            )
        counts = {
            "entries about switched versions": count or 0,
            "entries about copies at other places": self._outside(line_id)[0],
        }
        return [LineHolding(kind=kind, count=n) for kind, n in counts.items() if n]

    def delete_line(self, line_id: str) -> None:
        """The entries in the activity log stay."""
        with self._session() as session:
            session.execute(delete(SwitchRow).where(SwitchRow.line_id == line_id))
            for table in (LineRow, ScalingRow, GuardrailsRow, GuardHitRow, FormRow, OutsideRow):
                session.execute(delete(table).where(table.line_id == line_id))

    def wait(self, line_id: str, seconds: float) -> bool:
        """For tests: until no switch of the line runs."""
        until = time.monotonic() + seconds
        with self._changed:
            return self._changed.wait_for(
                lambda: not self._queues.get(line_id), until - time.monotonic()
            )


def _switch(row: SwitchRow) -> Switch:
    return Switch(
        id=row.id,
        line_id=row.line_id,
        from_version_id=row.from_version_id,
        to_version_id=row.to_version_id,
        is_rollback=row.is_rollback,
        state=SwitchState(row.state),
        started_at=row.started_at,
        ended_at=row.ended_at,
        had_break=row.had_break,
        reason=row.reason,
        next_step=row.next_step,
    )


def _as_serving_error(error: Exception) -> ServingError:
    if isinstance(error, ServingError):
        return error
    if isinstance(error, RegistryError | AppError):
        return ServingError(error.detail, next_step=error.next_step)
    log.error("Something unexpected in a switch", exc_info=error)
    return ServingError("Something went wrong.")


def trigger_of(actor: Actor) -> Trigger:
    kind = TriggerKind.USER if actor.kind is ActorKind.USER else TriggerKind.API
    return Trigger(kind=kind, name="The app" if actor == THE_APP else actor.name)


def _duration(seconds: float) -> str:
    return f"{seconds:.0f} seconds" if seconds < 90 else f"{seconds / 60:.0f} minutes"
